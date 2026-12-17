"""Cluster status, ping, tunnel, sync, discover, journal, and pool commands."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import typer
import yaml
from rich.panel import Panel
from rich.table import Table

from hexaqueue_cli.adapters.oci_pool import inspect_pool
from hexaqueue_cli.commands.cluster.app import app, console
from hexaqueue_cli.commands.cluster.ssh import (
    _auto_select_online_host,
    _build_ssh_remote_sync_cmd,
    _build_ssh_tunnel_cmd,
    _discover_candidates,
    _poll_health,
    _probe_health,
    _probe_single_candidate,
    _render_discovered_table,
    _resolve_admin_target,
    _resolve_cluster_endpoint,
    _resolve_tunnel_target,
    _stop_active_tunnels,
)
from hexaqueue_cli.infra.options import format_option, resolve_format
from hexaqueue_core.domain.credentials import discover_and_merge_env
from hexaqueue_core.domain.runner_config import (
    load_project_config,
    resolve_runner_config,
)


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
