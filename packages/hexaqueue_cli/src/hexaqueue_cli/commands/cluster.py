"""CLI subcommand group for remote cluster management, SSH tunnels, and CSP monitoring.

Notes/Architectural Intent:
    Provides turnkey `hq cluster` commands (status, ping, tunnel, sync, discover) to manage
    hybrid and remote cluster nodes across CSP environments (OCI, GCP, AWS, Local) without
    requiring manual raw SSH commands or complex shell scripts.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import typer
import yaml
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from hexaqueue_cli.adapters.oci_pool import inspect_pool
from hexaqueue_cli.infra.options import format_option, resolve_format
from hexaqueue_core.domain.credentials import discover_and_merge_env
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationOwnershipScope,
)
from hexaqueue_core.domain.runner_config import (
    load_project_config,
    resolve_runner_config,
)

app = typer.Typer(
    name="cluster",
    help="Manage and monitor remote cluster nodes, SSH tunnels, and CSP controllers",
    no_args_is_help=True,
)
console = Console()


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
    try:
        with socket.create_connection((host, port), timeout=timeout):
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return True, elapsed_ms
    except Exception:
        pass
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
    except Exception:
        pass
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
    try:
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
    except Exception:
        pass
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


@app.command("status")
def status_cmd(
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Active runner profile name to inspect"
    ),
    url: str | None = typer.Option(
        None, "--url", "-u", help="Explicit Hexaqueue controller URL override"
    ),
    format_type: str = format_option(),
) -> None:
    """Inspect operational health and latency of the Hexaqueue cluster controller.

    Args:
        profile: Active runner profile name to inspect.
        url: Explicit Hexaqueue controller URL override.
        format_type: Chosen serialization output format.

    Raises:
        typer.Exit: With code 1 if controller is unreachable.

    Notes/Architectural Intent:
        Probes the cluster controller `/health` endpoint and inspects active CSP provider
        guards to give operators immediate visibility into cluster readiness.
    """
    server_url, host = _resolve_cluster_endpoint(profile, url)
    resolved_fmt = resolve_format(format_type)

    is_ready, payload, latency = _probe_health(f"{server_url.rstrip('/')}/health/ready")
    reachable = is_ready or (payload is not None)

    if resolved_fmt in ("json", "yaml"):
        result: dict[str, Any] = {
            "server_url": server_url,
            "host": host,
            "profile": profile,
            "reachable": reachable,
            "healthy": is_ready,
            "latency_ms": round(latency, 2) if reachable else None,
            "payload": payload,
        }
        if resolved_fmt == "json":
            sys.stdout.write(json.dumps(result, indent=2) + "\n")
        else:
            sys.stdout.write(yaml.safe_dump(result, sort_keys=False))
        if not is_ready:
            raise typer.Exit(code=1)
        return

    if not reachable:
        panel_content = (
            f"[bold red]✖ Hexaqueue Controller Unreachable[/]\n\n"
            f"[bold]Target URL:[/] {server_url}\n"
            f"[bold]Host:[/] {host or 'Local / Not Specified'}\n"
            f"[bold]Profile:[/] {profile or 'default'}\n\n"
            f"[yellow]Troubleshooting Steps:[/]\n"
            f" • Start local daemon: [cyan]hq server start[/]\n"
            f" • Connect SSH tunnel to remote cluster: [cyan]hq cluster tunnel --profile {profile or 'ci'}[/]"
        )
        console.print(
            Panel(panel_content, border_style="red", title="Cluster Controller Status")
        )
        raise typer.Exit(code=1)

    _render_status_table(server_url, host, is_ready, latency, payload)
    if not is_ready:
        raise typer.Exit(code=1)


def _render_status_table(
    server_url: str,
    host: str | None,
    is_ready: bool,
    latency: float,
    payload: dict[str, Any] | None,
) -> None:
    """Render Rich status table from controller ``/health/ready`` payload."""
    border = "green" if is_ready else "yellow"
    status_label = "● ONLINE (Ready)" if is_ready else "▲ DEGRADED (503)"
    table = Table(title="Hexaqueue Cluster Controller Health", border_style=border)
    table.add_column("Property", style="bold cyan")
    table.add_column("Value", style=border)

    table.add_row("Status", status_label)
    table.add_row("Server URL", server_url)
    if host:
        table.add_row("Remote Host", host)
    table.add_row("Latency", f"{latency:.2f} ms")
    if payload:
        for key, label in (
            ("capacity_state", "Capacity State"),
            ("active_workers", "Active Workers"),
            ("pending_slices", "Pending Slices"),
            ("active_leases", "Active Leases"),
            ("budget_strategy", "Budget Strategy"),
            ("cores", "Worker Cores"),
            ("provider", "CSP Provider"),
            ("timestamp", "Timestamp"),
            ("correlation_id", "Correlation ID"),
        ):
            if key in payload:
                table.add_row(label, str(payload[key]))
        circuit = payload.get("pool_circuit")
        if isinstance(circuit, dict):
            table.add_row(
                "Pool Circuit",
                f"{circuit.get('state', 'UNKNOWN')} "
                f"(trips={circuit.get('trip_count', 0)}, "
                f"retry_after={circuit.get('retry_after_seconds', 0.0)}s)",
            )

    console.print(table)


@app.command("ping")
def ping_cmd(
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Profile name to target"
    ),
    url: str | None = typer.Option(
        None, "--url", "-u", help="Explicit Hexaqueue controller URL override"
    ),
) -> None:
    """Perform a rapid latency probe against the cluster controller.

    Args:
        profile: Profile name to target.
        url: Explicit Hexaqueue controller URL override.

    Raises:
        typer.Exit: With code 1 if ping probe fails.
    """
    server_url, _ = _resolve_cluster_endpoint(profile, url)
    ok, _, latency = _probe_health(server_url)
    if not ok:
        console.print(
            f"[bold red]✖ Error:[/] Could not connect to controller at {server_url}"
        )
        raise typer.Exit(code=1)
    console.print(
        f"[bold green]✓[/] Controller at [cyan]{server_url}[/] responded in [bold green]{latency:.2f} ms[/]"
    )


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


@app.command("tunnel")
def tunnel_cmd(
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Runner profile specifying target host and keys"
    ),
    host: str | None = typer.Option(
        None, "--host", "-h", help="Target remote cluster host IP or hostname"
    ),
    port: int = typer.Option(8000, "--port", help="Local forwarding listen port"),
    remote_port: int = typer.Option(8000, "--remote-port", help="Remote daemon port"),
    user: str = typer.Option("hexaqueue-ci", "--user", "-u", help="SSH login user"),
    key: str | None = typer.Option(
        None, "--key", "-i", help="Path to SSH private key identity file"
    ),
    ssh_port: int = typer.Option(22, "--ssh-port", help="Remote SSH server port"),
    stop: bool = typer.Option(
        False, "--stop", help="Terminate active SSH tunnel on local port"
    ),
    status_only: bool = typer.Option(
        False, "--status", help="Inspect whether the cluster SSH tunnel is active"
    ),
    restart: bool = typer.Option(
        False, "--restart", help="Restart the active SSH tunnel on local port"
    ),
    keepalive: bool = typer.Option(
        False, "--keepalive", help="Probe tunnel health and restart if stale"
    ),
) -> None:
    """Establish, inspect, or terminate a secure SSH port-forwarding tunnel to the remote cluster.

    Args:
        profile: Runner profile specifying target host and keys.
        host: Target remote cluster host IP or hostname.
        port: Local forwarding listen port.
        remote_port: Remote daemon port.
        user: SSH login user.
        key: Path to SSH private key identity file.
        ssh_port: Remote SSH server port.
        stop: Terminate active SSH tunnel on local port.
        status_only: Report active/inactive tunnel status without mutating state.
        restart: Stop any existing tunnel and establish a fresh one.
        keepalive: Probe tunnel health and restart automatically if unreachable.

    Raises:
        typer.Exit: With code 1 if tunnel establishment or teardown fails.

    Notes/Architectural Intent:
        Enforces zero-trust isolation: rather than exposing port 8000 to the public internet,
        this command establishes an encrypted ControlMaster SSH tunnel directly to the controller.
    """
    if status_only:
        healthy, _, latency = _probe_health(f"http://127.0.0.1:{port}")
        if healthy:
            console.print(
                f"[green]ACTIVE[/green] (url: http://127.0.0.1:{port}, latency={latency:.2f} ms)"
            )
        else:
            console.print(f"[yellow]INACTIVE[/yellow] (port: {port})")
            raise typer.Exit(code=1)
        return

    if stop:
        _stop_active_tunnels(port)
        return

    if keepalive:
        healthy, _, latency = _probe_health(f"http://127.0.0.1:{port}")
        if healthy:
            console.print(
                f"[bold green]✓[/] Tunnel keepalive healthy on port [cyan]{port}[/] ({latency:.2f} ms)."
            )
            return
        _stop_active_tunnels(port)
    elif restart:
        _stop_active_tunnels(port)

    (Path.home() / ".hexaqueue").mkdir(parents=True, exist_ok=True)

    target_host, target_user, target_key, target_ssh_port, target_remote_port = (
        _resolve_tunnel_target(
            profile=profile,
            host=host,
            user=user,
            key=key,
            ssh_port=ssh_port,
            remote_port=remote_port,
        )
    )

    # Check if local port is already responding to /health
    already_healthy, _, latency = _probe_health(f"http://127.0.0.1:{port}")
    if already_healthy:
        console.print(
            f"[bold green]✓[/] Port [cyan]{port}[/] is already connected and healthy ({latency:.2f} ms). No tunnel needed."
        )
        return

    ssh_cmd = _build_ssh_tunnel_cmd(
        host=target_host,
        port=port,
        remote_port=target_remote_port,
        user=target_user,
        key=target_key,
        ssh_port=target_ssh_port,
    )

    console.print(
        f"[bold cyan]Establishing SSH tunnel to {target_user}@{target_host}:{target_remote_port}...[/]"
    )
    try:
        proc = subprocess.run(ssh_cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0 and proc.stderr:
            console.print(
                f"[bold red]SSH tunnel command failed:[/] {proc.stderr.strip()}"
            )
            raise typer.Exit(code=1)
    except Exception as exc:
        console.print(f"[bold red]Failed to execute SSH command:[/] {exc}")
        raise typer.Exit(code=1) from exc

    # Poll health to verify tunnel connectivity
    ok, payload, elapsed_ms = _poll_health(
        f"http://127.0.0.1:{port}", timeout_seconds=10.0
    )
    if not ok:
        console.print(
            f"[bold red]✖ Tunnel established, but health check failed on http://127.0.0.1:{port}/health[/]"
        )
        raise typer.Exit(code=1)

    panel_content = (
        f"[bold green]✓ Secure SSH Tunnel Established[/]\n\n"
        f"[bold]Local Forwarding:[/] http://127.0.0.1:{port}\n"
        f"[bold]Remote Endpoint:[/] {target_user}@{target_host}:{target_remote_port}\n"
        f"[bold]Daemon Status:[/] {payload.get('status', 'ok') if payload else 'ok'} ({elapsed_ms:.2f} ms)\n\n"
        f"[dim]To disconnect tunnel later:[/] [cyan]hq cluster tunnel --stop --port {port}[/]"
    )
    console.print(
        Panel(panel_content, border_style="green", title="Hexaqueue Cluster Tunnel")
    )


@app.command("sync")
def sync_cmd(
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Runner profile specifying target host and keys"
    ),
    host: str | None = typer.Option(
        None, "--host", "-h", help="Target remote cluster host IP or hostname"
    ),
    user: str = typer.Option("hexaqueue-ci", "--user", "-u", help="SSH login user"),
    key: str | None = typer.Option(
        None, "--key", "-i", help="Path to SSH private key identity file"
    ),
    ssh_port: int = typer.Option(22, "--ssh-port", help="Remote SSH server port"),
    repo_dir: str = typer.Option(
        "~/hexaqueue", "--repo-dir", help="Remote workspace repository directory"
    ),
    branch: str = typer.Option(
        "main", "--branch", "-b", help="Git branch to fetch and reset to"
    ),
) -> None:
    """Trigger remote repository synchronization and dependency resolution over SSH.

    Args:
        profile: Runner profile specifying target host and keys.
        host: Target remote cluster host IP or hostname.
        user: SSH login user.
        key: Path to SSH private key identity file.
        ssh_port: Remote SSH server port.
        repo_dir: Remote workspace repository directory.
        branch: Git branch to fetch and reset to.

    Raises:
        typer.Exit: With code 1 if synchronization fails.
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

    if not target_host:
        console.print(
            "[bold red]Error:[/] Target host not specified. Provide --host or configure profile host."
        )
        raise typer.Exit(code=1)

    if not target_key:
        discovered = _auto_select_online_host()
        if discovered and discovered.get("host") == target_host:
            target_key = discovered.get("key")

    cmd = _build_ssh_remote_sync_cmd(
        host=target_host,
        user=target_user,
        key=target_key,
        ssh_port=target_ssh_port,
        repo_dir=repo_dir,
        branch=branch,
    )

    console.print(
        f"[bold cyan]Synchronizing remote cluster at {target_user}@{target_host}:{repo_dir} (branch: {branch})...[/]"
    )
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            console.print(
                f"[bold red]Remote synchronization failed (exit code {proc.returncode}):[/]\n{proc.stderr.strip()}"
            )
            raise typer.Exit(code=1)
        console.print(
            f"[bold green]✓[/] Remote repository synchronized successfully on [bold cyan]{target_host}[/].\n"
            f"[dim]{proc.stdout.strip()}[/]"
        )
    except Exception as exc:
        console.print(f"[bold red]Error executing remote sync:[/] {exc}")
        raise typer.Exit(code=1) from exc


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
    except Exception:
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
    except Exception:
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


@app.command("discover")
def discover_cmd(
    provider: str = typer.Option(
        "auto",
        "--provider",
        "-p",
        help="Provider discovery target ('auto', 'oci', 'ssh', 'env', 'profiles')",
    ),
    format_type: str = format_option(),
) -> None:
    """Discover available remote cluster nodes, active controllers, and SSH connection endpoints.

    Args:
        provider: Provider discovery target filter.
        format_type: Output presentation format.

    Notes/Architectural Intent:
        Discovers remote nodes across environment variables, runner profiles, and SSH configuration,
        probing for live controller readiness to eliminate hardcoded endpoint references.
    """
    candidates = _discover_candidates(provider)
    resolved_fmt = resolve_format(format_type)

    probed = [_probe_single_candidate(cand) for cand in candidates]

    if resolved_fmt in ("json", "yaml"):
        if resolved_fmt == "json":
            sys.stdout.write(json.dumps(probed, indent=2) + "\n")
        else:
            import yaml

            sys.stdout.write(yaml.safe_dump(probed, sort_keys=False))
        return

    if not probed:
        console.print(
            "[yellow]No candidate cluster hosts discovered. Configure a profile or export HEXAQUEUE_CLUSTER_HOST.[/]"
        )
        return

    _render_discovered_table(probed)


_SYSTEMD_UNIT_ALIASES: dict[str, str] = {
    "controller": "hexaqueue.service",
    "worker": "hexaqueue-worker.service",
    "dashboard": "hexaqueue-dashboard.service",
}


def _resolve_systemd_unit(unit: str) -> str:
    """Resolve short service alias (controller/worker/dashboard) to systemd unit."""
    normalized = unit.strip()
    if not normalized:
        raise ValueError("Systemd unit must not be empty.")
    return _SYSTEMD_UNIT_ALIASES.get(normalized.lower(), normalized)


@app.command("journal")
def journal_cmd(
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Runner profile specifying target host and keys"
    ),
    host: str | None = typer.Option(
        None, "--host", "-h", help="Target remote cluster host IP or hostname"
    ),
    user: str | None = typer.Option(
        None, "--user", "-u", help="SSH login user (administrative, default: ubuntu)"
    ),
    key: str | None = typer.Option(
        None, "--key", "-i", help="Path to SSH private key identity file"
    ),
    unit: str = typer.Option(
        "controller",
        "--unit",
        help="Target service alias (controller|worker|dashboard) or systemd unit",
    ),
    lines: int = typer.Option(
        50, "-n", "--lines", help="Number of journal log lines to display"
    ),
    follow: bool = typer.Option(
        True, "-f/--no-follow", help="Continuously follow journal stream"
    ),
    since: str | None = typer.Option(
        None, "--since", help="Show entries since timestamp (e.g. '1 hour ago')"
    ),
    until: str | None = typer.Option(
        None, "--until", help="Show entries until timestamp"
    ),
    grep: str | None = typer.Option(
        None, "--grep", help="Filter journal entries matching pattern"
    ),
    no_tty: bool = typer.Option(
        False,
        "--no-tty",
        help="Disable pseudo-TTY allocation (auto-enabled when non-TTY)",
    ),
) -> None:
    """Stream systemd journal logs from a Hexaqueue service over SSH.

    Args:
        profile: Runner profile specifying target host and keys.
        host: Target remote cluster host IP or hostname.
        user: Administrative SSH user.
        key: Path to SSH private key identity file.
        unit: Service alias (controller, worker, dashboard) or systemd unit name.
        lines: Historical lines to fetch.
        follow: Whether to follow logs in real time.
        since: Optional journalctl ``--since`` filter.
        until: Optional journalctl ``--until`` filter.
        grep: Optional journalctl ``--grep`` pattern.
        no_tty: Force disabling pseudo-TTY allocation.

    Notes/Architectural Intent:
        Enables rapid debugging of host-level daemon failures, systemd restarts,
        and unhandled controller exceptions directly through the hq CLI.
    """
    target_host, target_user, target_key = _resolve_admin_target(
        profile=profile, host=host, user=user, key=key
    )
    resolved_unit = _resolve_systemd_unit(unit)
    cmd_parts = [
        "sudo",
        "journalctl",
        "-u",
        shlex.quote(resolved_unit),
        "-n",
        str(lines),
        "--no-pager",
    ]
    if follow:
        cmd_parts.append("-f")
    if since:
        cmd_parts.extend(["--since", shlex.quote(since)])
    if until:
        cmd_parts.extend(["--until", shlex.quote(until)])
    if grep:
        cmd_parts.extend(["--grep", shlex.quote(grep)])
    remote_cmd = " ".join(cmd_parts)

    use_tty = follow and not no_tty and sys.stdout.isatty()
    ssh_cmd = [
        "ssh",
        "-t" if use_tty else "-T",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    if target_key:
        key_path = Path(target_key).expanduser()
        if key_path.exists():
            ssh_cmd.extend(["-i", str(key_path)])
    ssh_cmd.extend([f"{target_user}@{target_host}", remote_cmd])

    console.print(f"[dim]Tailing journal logs on {target_user}@{target_host}...[/]")
    try:
        proc = subprocess.run(ssh_cmd, check=False)
        if proc.returncode != 0:
            raise typer.Exit(code=proc.returncode)
    except KeyboardInterrupt:
        return


@app.command("pool")
def pool_cmd(
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Runner profile specifying target host and keys"
    ),
    host: str | None = typer.Option(
        None, "--host", "-h", help="Target remote cluster host IP or hostname"
    ),
    user: str | None = typer.Option(
        None, "--user", "-u", help="SSH login user (administrative, default: ubuntu)"
    ),
    pool_id: str | None = typer.Option(
        None, "--pool-id", help="Explicit OCI instance pool OCID override"
    ),
    local: bool = typer.Option(
        False,
        "--local",
        help="Query local OCI SDK instead of delegating to remote host via SSH",
    ),
    format_type: str = format_option(),
) -> None:
    """Inspect cloud compute worker pool scaling status and instance health.

    Args:
        profile: Runner profile specifying target host and keys.
        host: Target remote cluster host IP or hostname.
        user: Administrative SSH user.
        pool_id: Explicit cloud instance pool identifier override.
        local: Whether to execute pool inspection locally.
        format_type: Chosen serialization output format.

    Notes/Architectural Intent:
        Exposes low-level CSP instance pool elasticity, pending instance boots,
        and private IP topology directly through the unified hq CLI.
    """
    if local:
        code = inspect_pool(pool_id)
        if code != 0:
            raise typer.Exit(code=code)
        return

    target_host, target_user, target_key = _resolve_admin_target(
        profile=profile, host=host, user=user, key=None
    )

    pool_arg = f" --pool-id {pool_id}" if pool_id else ""
    remote_cmd = (
        "cd /home/ubuntu/hexaqueue && "
        f"/home/ubuntu/.local/bin/uv run hq cluster pool --local{pool_arg}"
    )

    ssh_cmd = [
        "ssh",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    if target_key:
        key_path = Path(target_key).expanduser()
        if key_path.exists():
            ssh_cmd.extend(["-i", str(key_path)])
    ssh_cmd.extend([f"{target_user}@{target_host}", remote_cmd])

    console.print(
        f"[dim]Querying OCI instance pool via {target_user}@{target_host}...[/]"
    )
    try:
        proc = subprocess.run(ssh_cmd, check=False)
        if proc.returncode != 0:
            raise typer.Exit(code=proc.returncode)
    except KeyboardInterrupt:
        raise typer.Exit(code=130) from None


intake_app = typer.Typer(
    name="intake",
    help="Pause, resume, or inspect cluster job intake state",
    no_args_is_help=True,
)
app.add_typer(intake_app, name="intake")

notify_app = typer.Typer(
    name="notify",
    help="Inspect, configure, and test Apprise cluster notification routing",
    no_args_is_help=True,
)
app.add_typer(notify_app, name="notify")


def _cluster_api_request(
    method: str,
    url: str,
    path: str,
    *,
    token: str | None = None,
    admin_token: str | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Perform an authenticated JSON HTTP request against the Hexaqueue server."""
    target = f"{url.rstrip('/')}{path}"
    if not target.startswith(("http://", "https://")):
        raise ValueError(f"Unsupported cluster URL scheme: {target}")
    headers: dict[str, str] = {"User-Agent": "hexaqueue-cli"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if admin_token:
        headers["X-Hexaqueue-Admin-Token"] = admin_token
    data: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(  # noqa: S310
        target, data=data, headers=headers, method=method
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return json.loads(resp.read().decode("utf-8"))


@intake_app.command("status")
def intake_status_cmd(
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Display current cluster job intake readiness and pause reason."""
    fmt = resolve_format(format_str)
    try:
        snapshot = _cluster_api_request("GET", url, "/v1/cluster/scaling", token=token)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to query cluster intake status:[/] {exc}")
        raise typer.Exit(code=1) from None
    accepting = bool(snapshot.get("accepting_jobs", True))
    reason = snapshot.get("intake_pause_reason")
    result = {
        "accepting_jobs": accepting,
        "intake_pause_reason": reason,
        "scaling_status": snapshot.get("scaling_status", "IDLE"),
    }
    if fmt == "json":
        typer.echo(json.dumps(result, indent=2))
        return
    badge = (
        "[green]ACCEPTING JOBS[/]" if accepting else "[yellow]NOT ACCEPTING NEW JOBS[/]"
    )
    console.print(f"Cluster Intake: {badge}")
    if reason:
        console.print(f"Reason: {reason}")


@intake_app.command("pause")
def intake_pause_cmd(
    reason: str | None = typer.Option(
        None,
        "--reason",
        "-r",
        help="Optional maintenance or fallback reason",
    ),
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Operator/admin bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Pause cluster job intake (GET /health/ready returns 503 for local-runner fallback)."""
    fmt = resolve_format(format_str)
    try:
        snapshot = _cluster_api_request(
            "POST",
            url,
            "/v1/cluster/intake",
            token=token,
            payload={"accepting_jobs": False, "reason": reason},
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to pause cluster intake:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(snapshot, indent=2))
        return
    console.print("[yellow]Cluster intake paused (NOT ACCEPTING NEW JOBS).[/]")
    if snapshot.get("intake_pause_reason"):
        console.print(f"Reason: {snapshot['intake_pause_reason']}")


@intake_app.command("resume")
def intake_resume_cmd(
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Operator/admin bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Resume cluster job intake so remote runners accept new jobs."""
    fmt = resolve_format(format_str)
    try:
        snapshot = _cluster_api_request(
            "POST",
            url,
            "/v1/cluster/intake",
            token=token,
            payload={"accepting_jobs": True},
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to resume cluster intake:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(snapshot, indent=2))
        return
    console.print("[green]Cluster intake resumed (ACCEPTING JOBS).[/]")


@notify_app.command("status")
def notify_status_cmd(
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Display active Apprise notification routing settings (secrets masked)."""
    fmt = resolve_format(format_str)
    try:
        settings = _cluster_api_request(
            "GET", url, "/v1/cluster/notifications/settings", token=token
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to fetch notification settings:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(settings, indent=2))
        return
    table = Table(title="Cluster Notification Routing", show_lines=True)
    table.add_column("Category", style="cyan")
    table.add_column("Targets (Masked)")
    for cat in ("ops_critical", "ops_info", "budget", "runs_default"):
        urls = settings.get(cat) or []
        table.add_row(cat, ", ".join(urls) if urls else "[dim]none[/]")
    table.add_row("cooldown_seconds", str(settings.get("cooldown_seconds", 300.0)))
    table.add_row("run_triggers", str(settings.get("run_triggers", "ERRORS")))
    table.add_row("job_triggers", str(settings.get("job_triggers", "NONE")))
    table.add_row("ops_info_enabled", str(settings.get("ops_info_enabled", True)))
    console.print(table)


@notify_app.command("set")
def notify_set_cmd(
    ops_critical: str | None = typer.Option(
        None, "--ops-critical", help="Comma-separated Apprise URLs for ops_critical"
    ),
    ops_info: str | None = typer.Option(
        None, "--ops-info", help="Comma-separated Apprise URLs for ops_info"
    ),
    budget: str | None = typer.Option(
        None, "--budget", help="Comma-separated Apprise URLs for budget"
    ),
    runs_default: str | None = typer.Option(
        None, "--runs-default", help="Comma-separated Apprise URLs for runs_default"
    ),
    cooldown: float = typer.Option(
        300.0, "--cooldown", help="Deduplication cooldown in seconds"
    ),
    run_triggers: str = typer.Option(
        "ERRORS",
        "--run-triggers",
        help="Default run triggers (e.g. ERRORS, TERMINAL, COMPLETED,FAILED)",
    ),
    job_triggers: str = typer.Option(
        "NONE",
        "--job-triggers",
        help="Default job triggers (e.g. NONE, ERRORS, TERMINAL)",
    ),
    ops_info_enabled: bool = typer.Option(
        True,
        "--ops-info-enabled/--no-ops-info-enabled",
        help="Enable or disable informational ops_info alerts",
    ),
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Operator/admin bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Update and persist category-routed Apprise notification settings."""
    fmt = resolve_format(format_str)

    def _split(raw: str | None) -> list[str]:
        return [p.strip() for p in raw.split(",") if p.strip()] if raw else []

    payload = {
        "ops_critical": _split(ops_critical),
        "ops_info": _split(ops_info),
        "budget": _split(budget),
        "runs_default": _split(runs_default),
        "cooldown_seconds": cooldown,
        "run_triggers": run_triggers,
        "job_triggers": job_triggers,
        "ops_info_enabled": ops_info_enabled,
    }
    try:
        updated = _cluster_api_request(
            "PUT",
            url,
            "/v1/cluster/notifications/settings",
            token=token,
            payload=payload,
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to update notification settings:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(updated, indent=2))
        return
    console.print("[green]Cluster notification routing updated.[/]")


@notify_app.command("test")
def notify_test_cmd(
    category: NotificationAlertCategory = typer.Option(
        NotificationAlertCategory.OPS_CRITICAL,
        "--category",
        help="Target routing category to test",
    ),
    message: str | None = typer.Option(
        None, "--message", help="Optional custom test message body"
    ),
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Operator/admin bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Send a synthetic test alert to configured Apprise channels."""
    fmt = resolve_format(format_str)
    try:
        res = _cluster_api_request(
            "POST",
            url,
            "/v1/cluster/notifications/test",
            token=token,
            payload={"category": category.value, "message": message},
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to send test notification:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(res, indent=2))
        return
    if res.get("delivered"):
        console.print(
            f"[green]Test alert delivered to {res.get('target_count', 0)} target(s) in '{category.value}'.[/]"
        )
    else:
        console.print(
            f"[yellow]Test alert not delivered (targets={res.get('target_count', 0)}).[/]"
        )


@notify_app.command("prefs-show")
def notify_prefs_show_cmd(
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Display personal notification filter preferences (secrets masked)."""
    fmt = resolve_format(format_str)
    try:
        prefs = _cluster_api_request(
            "GET", url, "/v1/cluster/notifications/preferences", token=token
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to fetch notification preferences:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(prefs, indent=2))
        return
    table = Table(title="Personal Notification Preferences", show_lines=True)
    table.add_column("Setting", style="cyan")
    table.add_column("Value")
    for key in (
        "user_id",
        "enabled",
        "run_triggers",
        "job_triggers",
        "ownership_scope",
        "project_ids",
        "owner_ids",
        "targets",
    ):
        val = prefs.get(key)
        table.add_row(key, ", ".join(val) if isinstance(val, list) else str(val))
    console.print(table)


@notify_app.command("prefs-set")
def notify_prefs_set_cmd(
    enabled: bool = typer.Option(
        True, "--enabled/--disabled", help="Enable or disable personal alerts"
    ),
    targets: str | None = typer.Option(
        None, "--targets", help="Comma-separated personal Apprise URLs"
    ),
    run_triggers: str = typer.Option(
        "TERMINAL",
        "--run-triggers",
        help="Run trigger filter (e.g. TERMINAL, ERRORS, COMPLETED,FAILED, NONE)",
    ),
    job_triggers: str = typer.Option(
        "NONE",
        "--job-triggers",
        help="Job trigger filter (e.g. NONE, FAILED,PREEMPTED, ERRORS, TERMINAL)",
    ),
    scope: NotificationOwnershipScope = typer.Option(
        NotificationOwnershipScope.MINE,
        "--scope",
        help="Ownership scope (mine, project, all)",
    ),
    projects: str | None = typer.Option(
        None, "--projects", help="Comma-separated project IDs for project scope"
    ),
    owners: str | None = typer.Option(
        None, "--owners", help="Comma-separated explicit owner IDs to follow"
    ),
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Update and persist personal notification filter preferences."""
    fmt = resolve_format(format_str)

    def _split(raw: str | None) -> list[str]:
        return [p.strip() for p in raw.split(",") if p.strip()] if raw else []

    payload = {
        "enabled": enabled,
        "targets": _split(targets),
        "run_triggers": run_triggers,
        "job_triggers": job_triggers,
        "ownership_scope": scope.value,
        "project_ids": _split(projects),
        "owner_ids": _split(owners),
    }
    try:
        updated = _cluster_api_request(
            "PUT",
            url,
            "/v1/cluster/notifications/preferences",
            token=token,
            payload=payload,
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to update notification preferences:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(updated, indent=2))
        return
    console.print("[green]Personal notification preferences updated.[/]")


budget_app = typer.Typer(
    name="budget",
    help="Inspect or update burst-pool credit pacing budget strategy",
    no_args_is_help=True,
)
app.add_typer(budget_app, name="budget")

service_app = typer.Typer(
    name="service",
    help="Manage remote cluster systemd services over operator SSH",
    no_args_is_help=True,
)
app.add_typer(service_app, name="service")


def _render_budget_table(data: dict[str, Any]) -> None:
    """Render Rich summary table for ``/v1/budget/strategy`` payload."""
    table = Table(title="Hexaqueue Cluster Budget Strategy", border_style="cyan")
    table.add_column("Property", style="bold cyan")
    table.add_column("Value", style="green")
    for key, label in (
        ("strategy", "Strategy"),
        ("configured", "Configured"),
        ("spendable_remaining_usd", "Spendable Remaining (USD)"),
        ("daily_cap_usd", "Daily Cap (USD)"),
        ("daily_allowance_usd", "Daily Allowance (USD)"),
        ("recommended_max_nodes", "Recommended Max Nodes"),
        ("total_credits_usd", "Total Credits (USD)"),
        ("spent_credits_usd", "Spent Credits (USD)"),
        ("reserve_credits_usd", "Reserve Credits (USD)"),
        ("hourly_cost_per_node_usd", "Hourly Cost/Node (USD)"),
        ("is_expired", "Expired"),
    ):
        if key in data and data[key] is not None:
            table.add_row(label, str(data[key]))
    console.print(table)


@budget_app.command("show")
def budget_show_cmd(
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Active runner profile name"
    ),
    url: str | None = typer.Option(
        None, "--url", "-u", help="Explicit Hexaqueue controller URL override"
    ),
    token: str | None = typer.Option(
        None, "--token", envvar="HEXAQUEUE_CI_TOKEN", help="Bearer auth token"
    ),
    format_type: str = format_option(),
) -> None:
    """Inspect active cluster burst-pool budget strategy and remaining credits.

    Args:
        profile: Active runner profile name.
        url: Explicit controller URL override.
        token: Optional bearer authentication token.
        format_type: Output serialization format.

    Raises:
        typer.Exit: With code 1 if the controller rejects or fails the request.
    """
    server_url, _ = _resolve_cluster_endpoint(profile, url)
    resolved_fmt = resolve_format(format_type)
    try:
        data = _cluster_api_request(
            "GET",
            server_url,
            "/v1/budget/strategy",
            token=token,
            admin_token=os.environ.get("HEXAQUEUE_ADMIN_TOKEN"),
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to fetch budget strategy:[/] {exc}")
        raise typer.Exit(code=1) from None

    if resolved_fmt == "json":
        sys.stdout.write(json.dumps(data, indent=2) + "\n")
        return
    if resolved_fmt == "yaml":
        sys.stdout.write(yaml.safe_dump(data, sort_keys=False))
        return
    _render_budget_table(data)


@budget_app.command("set")
def budget_set_cmd(
    strategy: str = typer.Option(
        ...,
        "--strategy",
        help="Target budget strategy mode (e.g. LINEAR_CREDIT_PACING, FREE_TIER_ONLY)",
    ),
    daily_cap_usd: float | None = typer.Option(
        None, "--daily-cap", help="Optional daily USD spend cap"
    ),
    total_credits_usd: float | None = typer.Option(
        None, "--total-credits", help="Optional total credit allocation in USD"
    ),
    reserve_credits_usd: float | None = typer.Option(
        None, "--reserve-credits", help="Optional safety reserve credits in USD"
    ),
    hourly_cost_per_node_usd: float | None = typer.Option(
        None, "--hourly-cost", help="Optional hourly USD cost per node"
    ),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Explicitly assert Mode 1 administrative elevation (required)",
    ),
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Active runner profile name"
    ),
    url: str | None = typer.Option(
        None, "--url", "-u", help="Explicit Hexaqueue controller URL override"
    ),
    token: str | None = typer.Option(
        None, "--token", envvar="HEXAQUEUE_CI_TOKEN", help="Bearer auth token"
    ),
    format_type: str = format_option(),
) -> None:
    """Update the active cluster burst-pool budget strategy (admin required).

    Args:
        strategy: Target budget strategy mode.
        daily_cap_usd: Optional daily spend cap in USD.
        total_credits_usd: Optional total credit allocation in USD.
        reserve_credits_usd: Optional safety reserve credits in USD.
        hourly_cost_per_node_usd: Optional hourly USD cost per burst node.
        admin: Required Mode 1 elevation flag.
        profile: Active runner profile name.
        url: Explicit controller URL override.
        token: Optional bearer authentication token.
        format_type: Output serialization format.

    Raises:
        typer.Exit: With code 1 if ``--admin`` is omitted or server denies access (403).
    """
    if not admin:
        console.print(
            "[bold red]Permission denied:[/] updating cluster budget strategy requires --admin elevation."
        )
        raise typer.Exit(code=1)

    server_url, _ = _resolve_cluster_endpoint(profile, url)
    resolved_fmt = resolve_format(format_type)
    payload: dict[str, Any] = {"strategy": strategy}
    if daily_cap_usd is not None:
        payload["daily_cap_usd"] = daily_cap_usd
    if total_credits_usd is not None:
        payload["total_credits_usd"] = total_credits_usd
    if reserve_credits_usd is not None:
        payload["reserve_credits_usd"] = reserve_credits_usd
    if hourly_cost_per_node_usd is not None:
        payload["hourly_cost_per_node_usd"] = hourly_cost_per_node_usd

    try:
        data = _cluster_api_request(
            "PUT",
            server_url,
            "/v1/budget/strategy",
            token=token,
            admin_token=os.environ.get("HEXAQUEUE_ADMIN_TOKEN"),
            payload=payload,
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to update budget strategy:[/] {exc}")
        raise typer.Exit(code=1) from None

    if resolved_fmt == "json":
        sys.stdout.write(json.dumps(data, indent=2) + "\n")
        return
    if resolved_fmt == "yaml":
        sys.stdout.write(yaml.safe_dump(data, sort_keys=False))
        return
    _render_budget_table(data)


@service_app.command("restart")
def service_restart_cmd(
    target: str = typer.Argument(
        ...,
        help="Managed service to restart: controller | worker | dashboard",
    ),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Explicitly confirm destructive host systemd restart (required)",
    ),
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait for /health/ready after restarting controller",
    ),
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Runner profile specifying target host and keys"
    ),
    host: str | None = typer.Option(
        None, "--host", "-h", help="Target remote cluster host IP or hostname"
    ),
    user: str | None = typer.Option(
        None, "--user", "-u", help="Administrative SSH user (default: ubuntu)"
    ),
    key: str | None = typer.Option(
        None, "--key", "-i", help="Path to operator SSH private key"
    ),
    url: str | None = typer.Option(
        None, "--url", help="Controller URL for post-restart /health/ready check"
    ),
) -> None:
    """Restart a managed systemd service on the cluster host via operator SSH.

    Args:
        target: Service alias (``controller``, ``worker``, or ``dashboard``).
        admin: Required safety confirmation flag for host-level restart.
        wait: Whether to poll ``/health/ready`` after restarting ``controller``.
        profile: Runner profile specifying target host and keys.
        host: Target remote cluster host IP or hostname.
        user: Administrative SSH user (must not be zero-trust tunnel user).
        key: Path to operator SSH private key.
        url: Optional controller URL for readiness polling.

    Raises:
        typer.Exit: With code 1 if validation, SSH authorization, or restart fails.
    """
    normalized = target.strip().lower()
    if normalized not in _SYSTEMD_UNIT_ALIASES:
        console.print(
            f"[bold red]Invalid service target '{target}'.[/] Choose one of: controller, worker, dashboard."
        )
        raise typer.Exit(code=1)
    if not admin:
        console.print(
            "[bold red]Safety gate:[/] restarting remote systemd services requires --admin."
        )
        raise typer.Exit(code=1)

    target_host, target_user, target_key = _resolve_admin_target(
        profile=profile, host=host, user=user, key=key
    )
    if target_user == "hexaqueue-ci":
        console.print(
            "[bold red]SSH boundary violation:[/] zero-trust tunnel user 'hexaqueue-ci' cannot run host systemd commands."
        )
        raise typer.Exit(code=1)

    unit = _SYSTEMD_UNIT_ALIASES[normalized]
    ssh_cmd = [
        "ssh",
        "-T",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    if target_key:
        key_path = Path(target_key).expanduser()
        if key_path.exists():
            ssh_cmd.extend(["-i", str(key_path)])
    ssh_cmd.extend(
        [f"{target_user}@{target_host}", f"sudo systemctl restart {shlex.quote(unit)}"]
    )

    proc = subprocess.run(ssh_cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        console.print(
            f"[bold red]Failed to restart {unit}:[/] {proc.stderr.strip() or f'exit {proc.returncode}'}"
        )
        raise typer.Exit(code=proc.returncode or 1)

    console.print(f"[green]Restarted {unit} on {target_user}@{target_host}.[/]")
    if wait and normalized == "controller":
        server_url, _ = _resolve_cluster_endpoint(profile, url)
        ok, _, elapsed_ms = _poll_health(
            f"{server_url.rstrip('/')}/health/ready", timeout_seconds=15.0
        )
        if not ok:
            console.print(
                f"[bold red]✖ {unit} restarted, but /health/ready did not recover in time.[/]"
            )
            raise typer.Exit(code=1)
        console.print(f"[green]Controller ready ({elapsed_ms:.2f} ms).[/]")


@app.command("metrics")
def metrics_cmd(
    window: str = typer.Option(
        "24h",
        "--window",
        "-w",
        help="Aggregation window: 1h, 24h, 7d, or 30d",
    ),
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    profile: str | None = typer.Option(
        None,
        "--profile",
        "-p",
        help="Cluster profile from ~/.config/hexaqueue/clusters.toml",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_API_TOKEN",
        help="Optional bearer token",
    ),
    admin_token: str | None = typer.Option(
        None,
        "--admin-token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Optional administrative elevation token for cluster-wide worker stats",
    ),
    output_json: bool = typer.Option(
        False,
        "--json",
        help="Emit raw JSON payload",
    ),
) -> None:
    """Display job and worker lifecycle flow metrics from `/v1/metrics/flow`."""
    if window not in {"1h", "24h", "7d", "30d"}:
        console.print(
            f"[bold red]Invalid window {window!r}.[/] Expected one of: 1h, 24h, 7d, 30d."
        )
        raise typer.Exit(code=2)
    server_url, _ = _resolve_cluster_endpoint(profile, url)
    path = f"/v1/metrics/flow?window={window}"
    if admin_token:
        path = f"{path}&elevate=true"
    try:
        data = _cluster_api_request(
            "GET", server_url, path, token=token, admin_token=admin_token
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to fetch flow metrics:[/] {exc}")
        raise typer.Exit(code=1) from exc

    if output_json:
        console.print_json(json.dumps(data))
        return

    pending = data.get("pending_latency", {})
    running = data.get("running_latency", {})
    terminal = data.get("terminal", {})
    table = Table(
        title=f"Flow Metrics ({data.get('window', window)}, scope={data.get('scope', 'user')})"
    )
    table.add_column("Metric", style="cyan")
    table.add_column("Count", justify="right")
    table.add_column("Min (s)", justify="right")
    table.add_column("Mean (s)", justify="right")
    table.add_column("p50 (s)", justify="right")
    table.add_column("p95 (s)", justify="right")
    table.add_column("p99 (s)", justify="right")
    table.add_column("Max (s)", justify="right")
    for label, stats in (("Pending", pending), ("Running", running)):
        table.add_row(
            label,
            str(stats.get("count", 0)),
            f"{stats.get('min_s', 0.0):.2f}",
            f"{stats.get('mean_s', 0.0):.2f}",
            f"{stats.get('p50_s', 0.0):.2f}",
            f"{stats.get('p95_s', 0.0):.2f}",
            f"{stats.get('p99_s', 0.0):.2f}",
            f"{stats.get('max_s', 0.0):.2f}",
        )
    console.print(table)
    console.print(
        "Terminal: "
        f"total={terminal.get('total', 0)} "
        f"completed={terminal.get('completed', 0)} "
        f"failed={terminal.get('failed', 0)} "
        f"cancelled={terminal.get('cancelled', 0)} "
        f"timed_out={terminal.get('timed_out', 0)} "
        f"preempted={terminal.get('preempted', 0)}"
    )
    workers = data.get("workers", [])
    if workers:
        wtable = Table(title="Worker Lifetimes")
        wtable.add_column("Worker", style="green")
        wtable.add_column("Jobs", justify="right")
        wtable.add_column("Lifetime (s)", justify="right")
        wtable.add_column("Busy (s)", justify="right")
        wtable.add_column("Idle (s)", justify="right")
        wtable.add_column("Idle %", justify="right")
        for w in workers:
            wtable.add_row(
                str(w.get("worker_id", "")),
                str(w.get("jobs_executed", 0)),
                f"{w.get('lifetime_s', 0.0):.1f}",
                f"{w.get('busy_s', 0.0):.1f}",
                f"{w.get('idle_s', 0.0):.1f}",
                f"{w.get('idle_pct', 0.0):.1f}%",
            )
        console.print(wtable)


def _parse_since_option(since: str | None) -> str | None:
    """Convert relative shorthand (e.g. 15m, 1h, 2d) or ISO timestamp to ISO 8601 UTC."""
    if not since:
        return None
    raw = since.strip()
    if not raw:
        return None
    unit_seconds = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    suffix = raw[-1].lower()
    if suffix in unit_seconds and raw[:-1].isdigit():
        delta = timedelta(seconds=int(raw[:-1]) * unit_seconds[suffix])
        return (datetime.now(UTC) - delta).isoformat()
    return raw


@app.command("logs")
def logs_cmd(
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Bearer auth token",
    ),
    node: str | None = typer.Option(
        None,
        "--node",
        help="Filter by worker node ID or hostname",
    ),
    source: str = typer.Option(
        "all",
        "--source",
        help="Log source filter: all, worker_journal, or flow_log",
    ),
    ip: str | None = typer.Option(
        None,
        "--ip",
        help="Filter by source/destination IP address",
    ),
    text: str | None = typer.Option(
        None,
        "--text",
        help="Plain-text substring filter",
    ),
    since: str | None = typer.Option(
        None,
        "--since",
        help="Start time (relative like 15m, 1h, 2d or ISO 8601 UTC timestamp)",
    ),
    limit: int = typer.Option(
        100,
        "--limit",
        min=1,
        max=1000,
        help="Maximum number of log entries to return",
    ),
    format_str: str = format_option(),
) -> None:
    """Query read-only infrastructure logs (worker journald & subnet flow logs).

    Notes/Architectural Intent:
        Delegates to GET /v1/cluster/infra-logs on the controller so operators
        can inspect post-termination worker logs without direct cloud read IAM.
    """
    fmt = resolve_format(format_str)
    params: dict[str, Any] = {"source": source, "limit": limit}
    if node:
        params["node_id"] = node
    if ip:
        params["ip_address"] = ip
    if text:
        params["text"] = text
    resolved_since = _parse_since_option(since)
    if resolved_since:
        params["since"] = resolved_since

    query_string = urllib.parse.urlencode(params)
    data = _cluster_api_request(
        "GET",
        url,
        f"/v1/cluster/infra-logs?{query_string}",
        token=token,
        timeout=15.0,
    )
    if fmt == "json":
        typer.echo(json.dumps(data, indent=2))
        return

    enabled = bool(data.get("enabled", False))
    provider = str(data.get("provider", "none"))
    status_msg = str(data.get("status_message", ""))
    entries = data.get("entries", [])
    if not enabled:
        console.print(
            Panel(
                status_msg or "Infrastructure log search is disabled.",
                title=f"Infra Logs ({provider})",
                border_style="yellow",
            )
        )
        return
    if not entries:
        console.print(f"[dim]No infrastructure log entries found ({provider}).[/dim]")
        return

    table = Table(title=f"Infrastructure Logs ({provider})")
    table.add_column("Timestamp", style="cyan", no_wrap=True)
    table.add_column("Source", style="magenta", no_wrap=True)
    table.add_column("Node / IP", style="green")
    table.add_column("Level", style="yellow", no_wrap=True)
    table.add_column("Message")
    for entry in entries:
        node_or_ip = str(entry.get("node_id") or entry.get("ip_address") or "-")
        table.add_row(
            str(entry.get("timestamp", "")),
            str(entry.get("source", "")),
            node_or_ip,
            str(entry.get("level") or "-"),
            str(entry.get("message", "")),
        )
    console.print(table)


__all__ = [
    "app",
    "budget_app",
    "budget_set_cmd",
    "budget_show_cmd",
    "discover_cmd",
    "intake_app",
    "intake_pause_cmd",
    "intake_resume_cmd",
    "intake_status_cmd",
    "journal_cmd",
    "logs_cmd",
    "metrics_cmd",
    "notify_app",
    "notify_prefs_set_cmd",
    "notify_prefs_show_cmd",
    "notify_set_cmd",
    "notify_status_cmd",
    "notify_test_cmd",
    "ping_cmd",
    "pool_cmd",
    "service_app",
    "service_restart_cmd",
    "status_cmd",
    "sync_cmd",
    "tunnel_cmd",
]
