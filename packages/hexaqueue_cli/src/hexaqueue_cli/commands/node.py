"""CLI subcommand group for compute node management and bastion access.

Notes/Architectural Intent:
    Provides `hq node` commands to inspect worker nodes and establish
    administrative bastion terminal sessions, enforcing explicit elevation.
"""

import asyncio
import contextlib
import os
import platform
import signal
import socket
import subprocess
from pathlib import Path
from uuid import uuid4

import typer
from rich.console import Console

from hexaqueue_cli.adapters.local import LocalClientAdapter, list_federated_nodes
from hexaqueue_cli.adapters.presenters import present_dto
from hexaqueue_cli.commands.node_controls import register_node_control_commands
from hexaqueue_cli.domain.contexts import resolve_contexts_path
from hexaqueue_cli.domain.models import NodesListReport
from hexaqueue_cli.domain.session import resolve_active_context
from hexaqueue_cli.infra.options import format_option, resolve_format, url_option
from hexaqueue_worker.adapters.agent import WorkerAgent, WorkerAgentConfig

app = typer.Typer(
    name="node",
    help="Inspect worker nodes and establish administrative bastion sessions",
    no_args_is_help=True,
)
console = Console()


@app.command("list")
def list_nodes_cmd(
    format_type: str = format_option(),
    user: str = typer.Option(
        "default", "--user", "-u", help="Requesting user identity"
    ),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    context: str | None = typer.Option(
        None, "--context", "-c", help="Named cluster context to query"
    ),
    all_clusters: bool = typer.Option(
        False,
        "--all-clusters",
        "--federated",
        help="Federate local workers with all configured remote cluster contexts",
    ),
    url: str | None = url_option(),
) -> None:
    """List registered compute worker nodes and their telemetry pulses.

    Args:
        format_type: Chosen serialization output format.
        user: Requesting user identity.
        admin: Explicit administrative elevation flag.
        context: Optional named cluster context override.
        all_clusters: Merge local workers alongside all saved remote contexts.
        url: Optional remote controller base URL.
    """
    resolved_fmt = resolve_format(format_type)

    async def _nodes() -> None:
        if all_clusters:
            try:
                nodes = await list_federated_nodes(user_id=user, elevate=admin)
                present_dto(NodesListReport(nodes=nodes), resolved_fmt, console=console)
            except Exception as exc:
                console.print(f"[bold red]Error fetching federated nodes:[/] {exc}")
                raise typer.Exit(code=1) from exc
            return

        client = (
            LocalClientAdapter(controller_url=url, context_name=context)
            if context is not None
            else LocalClientAdapter(controller_url=url)
        )
        effective_user = client._context_user_id if user == "default" else user
        try:
            nodes = await client.get_nodes(user_id=effective_user, elevate=admin)
            present_dto(NodesListReport(nodes=nodes), resolved_fmt, console=console)
        except Exception as exc:
            console.print(f"[bold red]Error fetching worker nodes:[/] {exc}")
            raise typer.Exit(code=1) from exc

    asyncio.run(_nodes())


@app.command("ssh")
def ssh_node_cmd(
    node_id: str = typer.Argument(
        ..., help="Target worker node ID or private IP to attach to"
    ),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Assert explicit administrative elevation for bastion shell access",
    ),
    user: str = typer.Option(
        "default",
        "--user",
        "-u",
        help="Requesting user identity",
    ),
    direct: bool = typer.Option(
        False,
        "--direct",
        help="Connect directly via SSH jump-host through controller instead of controller API session",
    ),
    jump_host: str | None = typer.Option(
        None,
        "--jump-host",
        help="Jump host public IP/hostname for direct connection",
    ),
    jump_user: str = typer.Option(
        "ubuntu",
        "--jump-user",
        help="Jump host SSH user",
    ),
    url: str | None = url_option(),
) -> None:
    """Open an administrative bastion terminal session on a worker node.

    Args:
        node_id: Target compute node worker ID or private IP.
        admin: Explicit administrative elevation confirmation.
        user: Requesting user identity.
        direct: Whether to connect directly via SSH jump host.
        jump_host: Public IP/hostname of jump host.
        jump_user: Administrative user on jump host.
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Enforces least privilege: connecting to worker node underlying infrastructure
        requires explicit administrative elevation (--admin). Direct mode allows
        out-of-band rescue when the in-band controller API is unreachable.
    """
    if not admin:
        console.print(
            f"[bold red]Permission denied:[/] Bastion shell access on node '{node_id}' "
            "requires explicit administrative elevation (--admin)."
        )
        raise typer.Exit(code=1)

    if direct:
        target_jump_host = jump_host or os.environ.get(
            "HEXAQUEUE_CLUSTER_HOST", "129.146.115.79"
        )
        target_jump_user = jump_user or os.environ.get("HEXAQUEUE_ADMIN_USER", "ubuntu")
        target = f"ubuntu@{node_id}"

        ssh_cmd = [
            "ssh",
            "-A",
            "-t",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-J",
            f"{target_jump_user}@{target_jump_host}",
            target,
        ]
        console.print(
            f"[dim]Connecting to {target} via jump host {target_jump_user}@{target_jump_host}...[/]"
        )
        try:
            proc = subprocess.run(ssh_cmd, check=False)
            if proc.returncode != 0:
                raise typer.Exit(code=proc.returncode)
            return
        except KeyboardInterrupt:
            raise typer.Exit(code=130) from None

    async def _ssh() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            session = await client.create_bastion_session(
                node_id=node_id, user_id=user, elevate=admin
            )
            console.print(
                f"[bold green]✓[/] Bastion terminal session '[bold cyan]{session.session_id}[/]' established on node '{node_id}'."
            )
        except Exception as exc:
            console.print(f"[bold red]Error opening bastion terminal:[/] {exc}")
            raise typer.Exit(code=1) from exc

    asyncio.run(_ssh())


def _resolve_workstation_pid_path() -> Path:
    """Return path to the local workstation worker PID file."""
    override = os.environ.get("HEXAQUEUE_WORKSTATION_PID_FILE", "").strip()
    if override:
        return Path(override)
    return resolve_contexts_path().parent / "workstation-worker.pid"


def _build_workstation_agent_config(
    *,
    context: str | None,
    url: str | None,
    token: str | None,
    pool: str | None,
    max_jobs: int,
    container: bool,
    max_cpu_pct: float | None,
    max_memory_mb: int | None,
    idle_only: bool,
    idle_timeout: float,
    worker_id: str | None,
    ac_only: bool = False,
    min_battery_pct: float | None = None,
    admin: bool = False,
    tier: str | None = None,
    ocpus: int | None = None,
    team_id: str | None = None,
) -> WorkerAgentConfig:
    """Resolve active context credentials and construct WorkerAgentConfig."""
    active_ctx = resolve_active_context(context)
    resolved_url = (
        url.rstrip("/")
        if url
        else (active_ctx.controller_url if active_ctx is not None else None)
    )
    if not resolved_url:
        msg = (
            "No controller URL resolved. Run 'hq context add' / 'hq auth login' "
            "or pass --url explicitly."
        )
        raise ValueError(msg)

    resolved_token = token
    if (
        resolved_token is None
        and active_ctx is not None
        and active_ctx.token is not None
    ):
        resolved_token = active_ctx.token.get_secret_value()

    if not admin and pool is not None:
        msg = (
            "--pool is only permitted with --admin; "
            "non-admin workstation nodes are always placed in the 'personal' pool."
        )
        raise ValueError(msg)
    resolved_tier = tier.upper() if tier else ("SHARED" if admin else "PERSONAL")
    if resolved_tier not in {"PERSONAL", "TEAM", "SHARED"}:
        msg = f"Invalid --tier '{tier}'. Must be one of: PERSONAL, TEAM, SHARED."
        raise ValueError(msg)
    resolved_pool = (
        (pool or resolved_tier.lower()).strip().lower() if admin else "personal"
    )
    hostname = socket.gethostname()
    resolved_worker_id = worker_id or f"{hostname}-{uuid4().hex[:6]}"
    labels: dict[str, str] = {
        "pool": resolved_pool,
        "os": platform.system().lower(),
        "arch": platform.machine().lower(),
        "workstation": "true",
        "max_jobs": str(max(1, max_jobs)),
        "container_isolation": "true" if container else "false",
    }
    host_cpus = max(1, os.cpu_count() or 1)
    resolved_ocpus = host_cpus if ocpus is None else max(1, min(ocpus, host_cpus))
    return WorkerAgentConfig(
        controller_url=resolved_url,
        auth_token=resolved_token,
        join_token=os.environ.get("HEXAQUEUE_JOIN_TOKEN"),
        worker_id=resolved_worker_id,
        hostname=hostname,
        ocpus=resolved_ocpus,
        labels=labels,
        max_jobs=max(1, max_jobs),
        max_cpu_pct=max_cpu_pct,
        max_memory_mb=max_memory_mb,
        idle_only=idle_only,
        ac_only=ac_only,
        min_battery_pct=min_battery_pct,
        trust_tier=resolved_tier,
        owner_id=active_ctx.user_id if active_ctx is not None else None,
        team_id=(team_id.strip() or None) if team_id else None,
        requested_admin=admin,
        idle_timeout_seconds=max(0.0, idle_timeout),
    )


@app.command("join")
def join_node_cmd(
    context: str | None = typer.Option(
        None, "--context", "-c", help="Named cluster context from contexts.toml"
    ),
    url: str | None = url_option(),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_TOKEN",
        help="Bearer or worker-scoped token override",
    ),
    pool: str | None = typer.Option(
        None,
        "--pool",
        help="Worker pool label (requires --admin; non-admin nodes always use 'personal')",
    ),
    max_jobs: int = typer.Option(
        1,
        "--max-jobs",
        "--concurrency",
        min=1,
        max=16,
        help="Maximum concurrent leased jobs/slices on this workstation",
    ),
    ocpus: int | None = typer.Option(
        None,
        "--ocpus",
        "--max-cpus",
        min=1,
        help="Maximum CPU cores advertised and exposed to task subprocesses (clamped to host CPU count)",
    ),
    container: bool = typer.Option(
        False,
        "--container",
        help="Advertise container isolation capability on this workstation",
    ),
    max_cpu_pct: float | None = typer.Option(
        None,
        "--max-cpu-pct",
        min=1.0,
        max=100.0,
        help="Pause lease polling when local CPU utilization exceeds this percentage",
    ),
    max_memory_mb: int | None = typer.Option(
        None,
        "--max-memory-mb",
        min=256,
        help="Pause lease polling when local used memory exceeds this MB threshold",
    ),
    idle_only: bool = typer.Option(
        False,
        "--idle-only",
        help="Pause lease polling when local workstation CPU utilization exceeds 50%",
    ),
    ac_only: bool = typer.Option(
        False,
        "--ac-only",
        help="Pause lease polling when running on battery power",
    ),
    min_battery_pct: float | None = typer.Option(
        None,
        "--min-battery-pct",
        min=1.0,
        max=100.0,
        help="Pause lease polling when discharging below this battery percentage",
    ),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Request admin-scoped TEAM or SHARED node registration (validated server-side)",
    ),
    tier: str | None = typer.Option(
        None,
        "--tier",
        help="Node trust tier (PERSONAL, TEAM, SHARED). Non-admin callers are always PERSONAL.",
    ),
    team_id: str | None = typer.Option(
        None,
        "--team-id",
        help="Optional team ID to bind a TEAM-tier worker node",
    ),
    idle_timeout: float = typer.Option(
        0.0,
        "--idle-timeout",
        min=0.0,
        help="Seconds of inactivity before exiting (0 stays attached until stopped)",
    ),
    worker_id: str | None = typer.Option(
        None, "--worker-id", help="Optional explicit worker ID"
    ),
) -> None:
    """Attach this workstation as a pull-based worker node to a Hexaqueue cluster.

    Notes/Architectural Intent:
        Uses outbound HTTP polling against SliceLeaseCoordinator so workstations
        behind NAT or Tailscale can execute slices without opening inbound ports.
    """
    try:
        config = _build_workstation_agent_config(
            context=context,
            url=url,
            token=token,
            pool=pool,
            max_jobs=max_jobs,
            container=container,
            max_cpu_pct=max_cpu_pct,
            max_memory_mb=max_memory_mb,
            idle_only=idle_only,
            idle_timeout=idle_timeout,
            worker_id=worker_id,
            ac_only=ac_only,
            min_battery_pct=min_battery_pct,
            admin=admin,
            tier=tier,
            ocpus=ocpus,
            team_id=team_id,
        )
    except ValueError as exc:
        console.print(f"[bold red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc

    pid_path = _resolve_workstation_pid_path()
    tier_path = pid_path.with_suffix(".tier")
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()), encoding="utf-8")
    tier_path.write_text(config.trust_tier.upper(), encoding="utf-8")

    agent = WorkerAgent(
        config=config,
        on_registered=lambda wid, pool_name, tier_name: console.print(
            f"[bold green]Registered[/] as [bold]{wid}[/] "
            f"(pool={pool_name}, tier={tier_name})"
        ),
    )
    console.print(
        f"[bold green]Joining[/] cluster [cyan]{config.controller_url}[/] "
        f"(pool={config.labels['pool']}, tier={config.trust_tier.upper()}, "
        f"ocpus={config.ocpus}, max_jobs={config.max_jobs})"
    )

    async def _run_worker() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, agent.stop)
        await agent.run()

    try:
        asyncio.run(_run_worker())
    except KeyboardInterrupt:
        agent.stop()
    finally:
        if pid_path.is_file() and pid_path.read_text(encoding="utf-8").strip() == str(
            os.getpid()
        ):
            pid_path.unlink(missing_ok=True)
            tier_path.unlink(missing_ok=True)


@app.command("leave")
def leave_node_cmd(
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Required to drain and leave TEAM or SHARED workstation workers",
    ),
) -> None:
    """Signal a running workstation pull-worker to drain and exit cleanly.

    Notes/Architectural Intent:
        Sends SIGTERM to the local workstation worker PID recorded by
        ``hq node join`` so active leases drain before process exit.
        ``PERSONAL`` nodes may be left freely by their owner; ``TEAM``,
        ``SHARED``, and legacy nodes without a ``.tier`` sidecar require
        ``--admin`` (fail closed).
    """
    pid_path = _resolve_workstation_pid_path()
    tier_path = pid_path.with_suffix(".tier")
    if not pid_path.is_file():
        console.print("[dim]No active workstation worker PID file found.[/dim]")
        return

    raw_pid = pid_path.read_text(encoding="utf-8").strip()
    if not raw_pid.isdigit():
        pid_path.unlink(missing_ok=True)
        tier_path.unlink(missing_ok=True)
        console.print("[yellow]Removed invalid workstation worker PID file.[/yellow]")
        return

    recorded_tier = (
        tier_path.read_text(encoding="utf-8").strip().upper()
        if tier_path.is_file()
        else "UNKNOWN"
    )
    if recorded_tier != "PERSONAL" and not admin:
        label = (
            f"a {recorded_tier} node"
            if recorded_tier in {"TEAM", "SHARED"}
            else "a node with missing .tier metadata"
        )
        console.print(f"[bold red]Error:[/] Leaving {label} requires --admin.")
        raise typer.Exit(code=1)

    pid = int(raw_pid)
    try:
        os.kill(pid, signal.SIGTERM)
        console.print(
            f"[bold green]✓[/] Sent graceful drain signal (SIGTERM) to workstation worker PID {pid}."
        )
    except ProcessLookupError:
        pid_path.unlink(missing_ok=True)
        tier_path.unlink(missing_ok=True)
        console.print(
            f"[yellow]Workstation worker PID {pid} is no longer running; cleaned stale PID file.[/yellow]"
        )


__all__ = [
    "app",
    "join_node_cmd",
    "leave_node_cmd",
    "list_nodes_cmd",
    "ssh_node_cmd",
]

register_node_control_commands(app)
