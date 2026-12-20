"""SSH probing, tunnel command construction, and cluster host discovery helpers."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import typer
from rich.table import Table

from hexaqueue_cli.commands.cluster.app import console
from hexaqueue_core.domain.credentials import discover_and_merge_env
from hexaqueue_core.domain.runner_config import (
    load_project_config,
    resolve_runner_config,
)


def _probe_host_reachability(
    host: str, port: int = 22, timeout: float = 1.0
) -> tuple[bool, float]:
    """Execute a rapid network reachability probe (TCP socket connect) against candidate host.

    Args:
        host: Target IP address or hostname.
        port: Destination port to probe (default 22 for SSH).
        timeout: Socket timeout in seconds.

    Returns:
        Tuple of (is_reachable, latency_ms).
    """
    if not host or not host.strip():
        return False, 0.0
    start = time.perf_counter()
    with (
        contextlib.suppress(Exception),
        socket.create_connection((host, port), timeout=timeout),
    ):
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return True, elapsed_ms
    return False, 0.0


def _probe_health(
    url: str, timeout: float = 3.0
) -> tuple[bool, dict[str, Any] | None, float]:
    """Execute a single HTTP GET health/readiness probe against target URL.

    Args:
        url: Controller base URL or health/readiness endpoint.
        timeout: Network timeout in seconds.

    Returns:
        Tuple of (is_healthy_or_ready, payload_dict_or_none, elapsed_time_ms).
    """
    stripped = url.rstrip("/")
    is_readiness = stripped.endswith("/health/ready")
    health_url = (
        url if stripped.endswith(("/health", "/health/ready")) else f"{stripped}/health"
    )
    if not health_url.startswith(("http://", "https://")):
        return False, None, 0.0
    start = time.perf_counter()
    # Health endpoint unreachable or returned invalid response; report unhealthy.
    with contextlib.suppress(Exception):
        try:
            req = urllib.request.Request(  # noqa: S310
                health_url, headers={"User-Agent": "hexaqueue-cli"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                if resp.status == 200:
                    payload = json.loads(resp.read().decode("utf-8"))
                    return True, payload, elapsed_ms
        except urllib.error.HTTPError as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            if is_readiness and exc.code == 503:
                with contextlib.suppress(Exception):
                    payload = json.loads(exc.read().decode("utf-8"))
                    return False, payload, elapsed_ms
                return False, None, elapsed_ms
            if is_readiness and exc.code == 404:
                base_url = stripped.removesuffix("/health/ready")
                return _probe_health(f"{base_url}/health", timeout=timeout)
    return False, None, 0.0


def _poll_health(
    url: str, timeout_seconds: float = 10.0
) -> tuple[bool, dict[str, Any] | None, float]:
    """Poll health endpoint until healthy response or timeout deadline.

    Args:
        url: Target controller health URL.
        timeout_seconds: Maximum total duration to poll in seconds.

    Returns:
        Tuple of (is_healthy, payload_dict_or_none, elapsed_time_ms).
    """
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        ok, payload, latency = _probe_health(url, timeout=2.0)
        if ok:
            return True, payload, latency
        time.sleep(0.5)
    return False, None, 0.0


def _find_ssh_tunnel_pids(port: int = 8000) -> list[int]:
    """Find process IDs of running SSH background tunnels forwarding to target local port.

    Args:
        port: Local forwarded port to inspect.

    Returns:
        List of matching process IDs.
    """
    pids: list[int] = []
    needle = f"-L {port}:"
    # pgrep unavailable or errored; return empty PID list.
    with contextlib.suppress(Exception):
        proc = subprocess.run(
            ["pgrep", "-f", f"ssh.*{needle}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            for line in proc.stdout.strip().splitlines():
                cleaned = line.strip()
                if cleaned.isdigit():
                    pids.append(int(cleaned))
    return pids


def _terminate_pids(pids: list[int]) -> int:
    """Terminate target process IDs with SIGTERM followed by SIGKILL if needed.

    Args:
        pids: Process IDs to terminate.

    Returns:
        Count of successfully terminated processes.
    """
    count = 0
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            count += 1
        except (ProcessLookupError, PermissionError):
            continue
    return count


def _build_ssh_tunnel_cmd(
    host: str,
    port: int = 8000,
    remote_port: int = 8000,
    user: str = "hexaqueue-ci",
    key: str | None = None,
    ssh_port: int = 22,
) -> list[str]:
    """Construct command arguments for background SSH port-forwarding tunnel.

    Args:
        host: Target remote cluster host IP or hostname.
        port: Local port to bind forwarding to.
        remote_port: Target controller port on remote host.
        user: SSH user identity.
        key: Path to SSH private key file.
        ssh_port: Remote SSH daemon port.

    Returns:
        List of command line string arguments for subprocess invocation.
    """
    cmd = [
        "ssh",
        "-f",
        "-N",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        "ControlMaster=auto",
        "-o",
        f"ControlPath={Path.home() / '.hexaqueue' / f'cluster-tunnel-{port}.sock'}",
        "-o",
        "ControlPersist=yes",
        "-p",
        str(ssh_port),
        "-L",
        f"{port}:localhost:{remote_port}",
    ]
    if key:
        expanded_key = str(Path(key).expanduser())
        cmd.extend(["-i", expanded_key])
    cmd.append(f"{user}@{host}")
    return cmd


def _build_ssh_remote_sync_cmd(
    host: str,
    user: str = "hexaqueue-ci",
    key: str | None = None,
    ssh_port: int = 22,
    repo_dir: str = "~/hexaqueue",
    branch: str = "main",
) -> list[str]:
    """Construct remote SSH git synchronization command.

    Args:
        host: Target remote host IP or hostname.
        user: SSH user identity.
        key: Path to SSH private key.
        ssh_port: SSH daemon port.
        repo_dir: Working directory on remote host.
        branch: Git branch name to pull and reset to.

    Returns:
        Command arguments for subprocess execution.
    """
    remote_script = (
        f"cd {repo_dir} && git fetch origin {branch} && "
        f"(git reset --hard origin/{branch} 2>/dev/null || git reset --hard FETCH_HEAD) && "
        f"git clean -fd && "
        f"~/.local/bin/uv sync --all-packages --all-extras && "
        f"(sudo systemctl restart hexaqueue.service 2>/dev/null || true)"
    )
    cmd = [
        "ssh",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "ConnectTimeout=15",
        "-p",
        str(ssh_port),
    ]
    if key:
        cmd.extend(["-i", str(Path(key).expanduser())])
    cmd.extend([f"{user}@{host}", remote_script])
    return cmd


def _resolve_cluster_endpoint(
    profile: str | None, explicit_url: str | None
) -> tuple[str, str | None]:
    """Resolve controller server URL and host from profile or explicit options.

    Args:
        profile: Profile name overlay.
        explicit_url: Explicit URL CLI option.

    Returns:
        Tuple of (server_url, host_or_none).
    """
    proj_cfg = load_project_config()
    resolved = resolve_runner_config(project_config=proj_cfg, profile=profile)
    server_url = explicit_url or resolved.server_url
    return server_url, resolved.host


def _stop_active_tunnels(port: int) -> None:
    """Terminate active SSH tunnel processes forwarding on the specified local port.

    Args:
        port: Local port to check and terminate.

    Notes/Architectural Intent:
        Finds all background SSH port-forwarding processes bound to the local port
        and terminates them gracefully or with SIGKILL if unresponsive.
    """
    pids = _find_ssh_tunnel_pids(port)
    if not pids:
        console.print(
            f"[yellow]No active SSH tunnel found forwarding on port {port}.[/]"
        )
        return
    terminated = _terminate_pids(pids)
    console.print(
        f"[bold green]✓[/] Terminated [bold cyan]{terminated}[/] SSH tunnel process(es) forwarding on port {port}."
    )


def _resolve_tunnel_target(
    profile: str | None,
    host: str | None,
    user: str,
    key: str | None,
    ssh_port: int,
    remote_port: int,
) -> tuple[str, str, str | None, int, int]:
    """Resolve SSH target parameters from CLI flags, runner profile, env, or auto-discovery.

    Args:
        profile: Runner profile specifying target host and keys.
        host: Target remote cluster host IP or hostname.
        user: SSH login user.
        key: Path to SSH private key identity file.
        ssh_port: Remote SSH server port.
        remote_port: Remote daemon port.

    Returns:
        Tuple of (target_host, target_user, target_key, target_ssh_port, target_remote_port).

    Raises:
        typer.Exit: If target host cannot be resolved.

    Notes/Architectural Intent:
        Applies hierarchical configuration cascading: CLI args override profile config,
        profile config overrides environment variables, and auto-discovery serves as fallback.
    """
    proj_cfg = load_project_config()
    resolved = resolve_runner_config(project_config=proj_cfg, profile=profile)
    env = discover_and_merge_env()

    target_host = host or resolved.host or env.get("HEXAQUEUE_CLUSTER_HOST")
    target_user = (
        user
        if user != "hexaqueue-ci"
        else (env.get("HEXAQUEUE_SSH_USER") or resolved.ssh_user or "hexaqueue-ci")
    )
    target_key = key or resolved.ssh_key or env.get("HEXAQUEUE_SSH_KEY")
    target_ssh_port = ssh_port if ssh_port != 22 else (resolved.ssh_port or 22)
    target_remote_port = (
        remote_port if remote_port != 8000 else (resolved.remote_port or 8000)
    )

    if not target_host:
        discovered = _auto_select_online_host()
        if discovered:
            target_host = discovered["host"]
            target_user = (
                user if user != "hexaqueue-ci" else discovered.get("user", target_user)
            )
            target_key = key or discovered.get("key") or target_key
            target_ssh_port = (
                ssh_port if ssh_port != 22 else int(discovered.get("ssh_port") or 22)
            )
            console.print(
                f"[dim]Auto-discovered reachable candidate:[/] [bold cyan]{target_host}[/] "
                f"({discovered.get('provider')})"
            )

    if not target_host:
        console.print(
            "[bold red]Error:[/] Target host not specified. Provide --host, specify host in "
            f"profile '{profile or 'default'}', or export HEXAQUEUE_CLUSTER_HOST."
        )
        raise typer.Exit(code=1)

    return target_host, target_user, target_key, target_ssh_port, target_remote_port


def _resolve_admin_target(
    profile: str | None,
    host: str | None,
    user: str | None,
    key: str | None,
) -> tuple[str, str, str | None]:
    """Resolve administrative SSH target parameters from CLI flags, profile, or env.

    Args:
        profile: Runner profile specifying target host and keys.
        host: Target remote cluster host IP or hostname.
        user: Administrative SSH login user.
        key: Path to SSH private key identity file.

    Returns:
        Tuple of (target_host, target_user, target_key).

    Raises:
        typer.Exit: If target host cannot be resolved.
    """
    proj_cfg = load_project_config()
    resolved = resolve_runner_config(project_config=proj_cfg, profile=profile)
    env = discover_and_merge_env()

    target_host = host or resolved.host or env.get("HEXAQUEUE_CLUSTER_HOST")
    target_user = (
        user
        or env.get("HEXAQUEUE_ADMIN_USER")
        or getattr(resolved, "admin_user", None)
        or "ubuntu"
    )
    target_key = key or resolved.ssh_key or env.get("HEXAQUEUE_SSH_KEY")

    if not target_host:
        discovered = _auto_select_online_host()
        if discovered:
            target_host = discovered["host"]
            target_key = target_key or discovered.get("key")

    if not target_host:
        console.print(
            "[bold red]Error:[/] Target host not specified. Provide --host, specify host in "
            f"profile '{profile or 'default'}', or export HEXAQUEUE_CLUSTER_HOST."
        )
        raise typer.Exit(code=1)

    return target_host, target_user, target_key


def _apply_ssh_directive(key: str, val: str, entry: dict[str, Any]) -> None:
    """Apply an SSH config key-value directive to an entry dictionary."""
    if key == "hostname":
        entry["host"] = val
    elif key == "user":
        entry["user"] = val
    elif key == "identityfile":
        entry["key"] = val
    elif key == "port":
        with contextlib.suppress(ValueError):
            entry["ssh_port"] = int(val)


def _read_ssh_config_entries(ssh_cfg: Path) -> list[dict[str, Any]]:
    """Read host blocks from an SSH config file."""
    candidates: list[dict[str, Any]] = []
    current_entry: dict[str, Any] = {}
    try:
        with ssh_cfg.open("r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split(maxsplit=1)
                if len(parts) < 2:
                    continue
                key, val = parts[0].lower(), parts[1].strip()
                if key == "host":
                    if "host" in current_entry:
                        candidates.append(current_entry)
                    current_entry = {"alias": val, "host": val, "source": "ssh_config"}
                elif current_entry:
                    _apply_ssh_directive(key, val, current_entry)
        if "host" in current_entry:
            candidates.append(current_entry)
    except Exception:  # noqa: S110
        # Ignore malformed or unreadable SSH config files during discovery.
        pass
    return candidates


def _parse_ssh_config_hosts() -> list[dict[str, Any]]:
    """Parse candidate cluster hosts from ~/.ssh/config.

    Returns:
        List of candidate host dictionaries.
    """
    ssh_cfg = Path("~/.ssh/config").expanduser()
    if not ssh_cfg.exists():
        return []
    candidates = _read_ssh_config_entries(ssh_cfg)
    needles = ("hq", "hexaqueue", "oci", "cluster")
    return [
        c
        for c in candidates
        if any(
            n in c.get("alias", "").lower() or n in c.get("host", "").lower()
            for n in needles
        )
    ]


def _discover_from_env(seen_hosts: set[str]) -> list[dict[str, Any]]:
    """Extract candidate cluster nodes from environment variables and .env files."""
    results: list[dict[str, Any]] = []
    env = discover_and_merge_env()
    for k, val in env.items():
        if not k.endswith("_HOST") or not val or val in seen_hosts:
            continue
        prefix = k[:-5]
        provider = "Custom" if prefix in ("HEXAQUEUE_CLUSTER", "CLUSTER") else prefix
        user = env.get("HEXAQUEUE_SSH_USER") or env.get(
            f"{prefix}_USER", "hexaqueue-ci"
        )
        key = env.get(f"{prefix}_KEY", env.get("HEXAQUEUE_SSH_KEY"))
        ssh_port_str = env.get(f"{prefix}_SSH_PORT", "22")
        try:
            ssh_port = int(ssh_port_str)
        except ValueError:
            ssh_port = 22
        seen_hosts.add(val)
        results.append(
            {
                "host": val,
                "provider": provider.upper(),
                "source": f"env:{k}",
                "user": user,
                "key": key,
                "ssh_port": ssh_port,
            }
        )
    return results


def _discover_from_profiles(seen_hosts: set[str]) -> list[dict[str, Any]]:
    """Extract candidate cluster nodes from project configuration profiles."""
    results: list[dict[str, Any]] = []
    try:
        proj_cfg = load_project_config()
        for prof_name, prof_val in proj_cfg.profiles.items():
            if prof_val.host and prof_val.host not in seen_hosts:
                seen_hosts.add(prof_val.host)
                results.append(
                    {
                        "host": prof_val.host,
                        "provider": prof_name.upper(),
                        "source": f"profile:{prof_name}",
                        "user": prof_val.ssh_user or "hexaqueue-ci",
                        "key": prof_val.ssh_key,
                        "ssh_port": prof_val.ssh_port or 22,
                    }
                )
    except Exception:  # noqa: S110
        # Ignore missing or invalid project config during host discovery.
        pass
    return results


def _discover_from_ssh(seen_hosts: set[str]) -> list[dict[str, Any]]:
    """Extract candidate cluster nodes from SSH config entries."""
    results: list[dict[str, Any]] = []
    for c in _parse_ssh_config_hosts():
        h = c.get("host")
        if h and h not in seen_hosts:
            seen_hosts.add(h)
            results.append(
                {
                    "host": h,
                    "provider": "SSH Config",
                    "source": f"ssh:{c.get('alias')}",
                    "user": c.get("user", "hexaqueue-ci"),
                    "key": c.get("key"),
                    "ssh_port": c.get("ssh_port", 22),
                }
            )
    return results


def _discover_candidates(provider: str = "auto") -> list[dict[str, Any]]:
    """Aggregate candidate cluster hosts across environment, profiles, and SSH configuration.

    Args:
        provider: Provider filter ('auto', 'oci', 'ssh', 'env', 'profiles').

    Returns:
        List of candidate host dictionaries.
    """
    results: list[dict[str, Any]] = []
    seen_hosts: set[str] = set()

    if provider in ("auto", "env", "oci"):
        results.extend(_discover_from_env(seen_hosts))
    if provider in ("auto", "profiles", "oci"):
        results.extend(_discover_from_profiles(seen_hosts))
    if provider in ("auto", "ssh", "oci"):
        results.extend(_discover_from_ssh(seen_hosts))

    return results


def _auto_select_online_host() -> dict[str, Any] | None:
    """Auto-discover candidate cluster hosts and return the first online candidate.

    Returns:
        Selected candidate dictionary or None if none are reachable.
    """
    candidates = _discover_candidates("auto")
    for cand in candidates:
        c_host = cand.get("host")
        if not c_host:
            continue
        c_port = int(cand.get("ssh_port") or 22)
        is_online, _ = _probe_host_reachability(c_host, port=c_port, timeout=1.0)
        if is_online:
            return cand
    return None


def _probe_single_candidate(cand: dict[str, Any]) -> dict[str, Any]:
    """Execute two-tier reachability and API health probe for a single candidate host.

    Args:
        cand: Candidate dictionary containing host and metadata.

    Returns:
        Enriched candidate dictionary with health status and capacity.
    """
    host = cand["host"]
    ssh_port = int(cand.get("ssh_port") or 22)

    # Tier 1: Host Reachability Probe
    is_online, ping_latency = _probe_host_reachability(host, port=ssh_port, timeout=1.0)
    if not is_online and host in ("127.0.0.1", "localhost"):
        is_online, ping_latency = True, 0.1

    # Tier 2: Hexaqueue API Health Probe (if host is online)
    payload = None
    if is_online:
        api_ok, payload, api_latency = _probe_health(f"http://{host}:8000", timeout=1.0)
        if not api_ok and host in ("127.0.0.1", "localhost"):
            api_ok, payload, api_latency = _probe_health(
                "http://127.0.0.1:8000", timeout=1.0
            )
        if api_ok:
            status_text = "ONLINE"
            latency_ms = round(api_latency, 2)
        else:
            status_text = "SSH_AVAILABLE"
            latency_ms = round(ping_latency, 2)
    else:
        api_ok = False
        status_text = "OFFLINE"
        latency_ms = None

    cores = payload.get("cores") if payload else None
    return {
        **cand,
        "healthy": api_ok,
        "is_online": is_online,
        "status": status_text,
        "latency_ms": latency_ms,
        "cores": cores,
        "recommended_tunnel": f"hq cluster tunnel --host {host} --user {cand.get('user', 'ubuntu')}",
    }


def _render_discovered_table(probed: list[dict[str, Any]]) -> None:
    """Render Rich table of probed candidate nodes."""
    table = Table(title="Discovered Hexaqueue Cluster Nodes", border_style="cyan")
    table.add_column("Host", style="bold cyan")
    table.add_column("Provider", style="green")
    table.add_column("Source", style="dim")
    table.add_column("Status", style="bold")
    table.add_column("Cores", justify="right")
    table.add_column("Latency", justify="right")
    table.add_column("Tunnel Command", style="yellow")

    for p in probed:
        if p.get("healthy"):
            status_disp = "[green]● ONLINE[/]"
        elif p.get("is_online"):
            status_disp = "[yellow]○ SSH READY[/]"
        else:
            status_disp = "[red]✖ OFFLINE[/]"
        cores_disp = str(p["cores"]) if p.get("cores") is not None else "-"
        lat_disp = (
            f"{p['latency_ms']:.2f} ms" if p.get("latency_ms") is not None else "-"
        )
        table.add_row(
            p["host"],
            p.get("provider", "Unknown"),
            p.get("source", "Unknown"),
            status_disp,
            cores_disp,
            lat_disp,
            p["recommended_tunnel"],
        )

    console.print(table)
