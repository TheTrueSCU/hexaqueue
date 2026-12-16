"""Main CLI entrypoint for hexaqueue (hq).

Notes/Architectural Intent:
    Root Typer application dispatching subcommands and top-level helpers
    (submit, status, jobs, list, logs, cancel, hold, release, stat, top, nodes,
    quota, exec, attach, why, explain, fairshare).
"""

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import typer
import yaml
from rich.console import Console
from rich.live import Live

from hexaqueue_cli.adapters.local import LocalClientAdapter
from hexaqueue_cli.adapters.presenter import CliPresenter
from hexaqueue_cli.adapters.presenters import present_dto
from hexaqueue_cli.commands.admin import app as admin_app
from hexaqueue_cli.commands.auth import app as auth_app
from hexaqueue_cli.commands.cluster import app as cluster_app
from hexaqueue_cli.commands.collateral import app as collateral_app
from hexaqueue_cli.commands.context import app as context_app
from hexaqueue_cli.commands.dashboard import app as dashboard_app
from hexaqueue_cli.commands.mcp import app as mcp_app
from hexaqueue_cli.commands.node import app as node_app
from hexaqueue_cli.commands.run import app as run_app
from hexaqueue_cli.commands.run import submit_cmd as run_submit_cmd
from hexaqueue_cli.commands.scanner import app as scanner_app
from hexaqueue_cli.commands.server import app as server_app
from hexaqueue_cli.commands.suite import app as suite_app
from hexaqueue_cli.commands.suite import run_suite_cmd
from hexaqueue_cli.commands.workflow import app as workflow_app
from hexaqueue_cli.domain.models import ClusterTopReport, JobListReport, NodesListReport
from hexaqueue_cli.domain.session import (
    set_active_controller_url,
    set_active_role,
)
from hexaqueue_cli.infra.options import (
    format_option,
    parse_group_path,
    resolve_format,
    url_option,
)
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_worker.domain.pty import PtySessionRequest

app = typer.Typer(
    name="hq",
    help="Hexaqueue - Cloud-Agnostic HPC Batch Scheduler and Distributed Job Orchestrator",
    no_args_is_help=True,
)
app.add_typer(admin_app, name="admin")
app.add_typer(auth_app, name="auth")
app.add_typer(dashboard_app, name="dashboard")
app.add_typer(cluster_app, name="cluster")
app.add_typer(context_app, name="context")
app.add_typer(run_app, name="run")
app.add_typer(workflow_app, name="workflow")
app.add_typer(suite_app, name="suite")
app.add_typer(collateral_app, name="collateral")
app.add_typer(node_app, name="node")
app.add_typer(server_app, name="server")
app.add_typer(mcp_app, name="mcp")
app.add_typer(scanner_app, name="scanner")
app.add_typer(scanner_app, name="scan")

console = Console()


@app.callback()
def main_callback(
    url: str | None = url_option(),
    role: str | None = typer.Option(
        None,
        "--role",
        help="Step-down active RBAC role for this invocation (e.g. viewer, user)",
    ),
) -> None:
    """Configure global controller connection and RBAC options for CLI invocations.

    Args:
        url: Optional remote Hexaqueue controller base URL override.
        role: Optional step-down RBAC active role override.

    Notes/Architectural Intent:
        Resets and stores root overrides on each invocation so
        ``hq --url ... --role ... <subcmd>`` propagates cleanly without leaks.
    """
    set_active_controller_url(url)
    set_active_role(role)


@app.command("submit")
def submit_cmd(
    spec_path: Path = typer.Argument(
        ...,
        help="Path to pipeline YAML spec or suite definition file",
        exists=True,
        readable=True,
    ),
    watch: bool = typer.Option(
        False, "--watch", "-w", help="Watch execution until completion"
    ),
    free_tier: bool = typer.Option(
        False,
        "--free-tier",
        help="Enable Free-Tier Safety Mode",
    ),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Assert explicit administrative elevation",
    ),
    user: str = typer.Option(
        "default",
        "--user",
        "-u",
        help="Submitting user identity",
    ),
    format_type: str = format_option(),
    url: str | None = url_option(),
) -> None:
    """Submit a workload run or suite definition file."""
    with spec_path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    if isinstance(raw, dict) and ("suites" in raw or "tasks" in raw or "tests" in raw):
        run_suite_cmd(
            suite_file=spec_path,
            user=user,
            admin=admin,
            format_type=format_type,
            url=url,
        )
        return

    run_submit_cmd(
        spec_path=spec_path,
        watch=watch,
        free_tier=free_tier,
        notify=None,
        notify_on="ERRORS",
        format_type=format_type,
        user=user,
        admin=admin,
        url=url,
    )


def _resolve_user(client: LocalClientAdapter, user: str) -> str:
    """Resolve effective user_id, honoring active context user when default."""
    return client._context_user_id if user == "default" else user


@app.command("jobs")
@app.command("list")
def jobs_cmd(
    run_id: str | None = typer.Option(
        None,
        "--run-id",
        "-r",
        help="Optional run identifier filter",
    ),
    user: str = typer.Option(
        "default",
        "--user",
        "-u",
        help="Requesting user identity",
    ),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Assert explicit administrative elevation to list all tenants' jobs",
    ),
    format_type: str = format_option(),
    url: str | None = url_option(),
) -> None:
    """List registered jobs across runs or within a specific run.

    Args:
        run_id: Optional run identifier filter.
        user: Requesting user identity.
        admin: Explicit administrative elevation flag.
        format_type: Output presentation format.
        url: Optional remote controller base URL.
    """
    resolved_fmt = resolve_format(format_type)

    async def _jobs() -> None:
        client = LocalClientAdapter(controller_url=url)
        effective_user = _resolve_user(client, user)
        try:
            jobs = await client.list_jobs(
                run_id=run_id, user_id=effective_user, elevate=admin
            )
            present_dto(JobListReport(jobs=jobs), resolved_fmt, console=console)
        except Exception as e:
            console.print(f"[bold red]Error listing jobs:[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_jobs())


@app.command("status")
def status_cmd(
    target_id: str = typer.Argument(..., help="Run ID or Job ID to inspect"),
    format_type: str = format_option(),
    user: str = typer.Option(
        "default", "--user", "-u", help="Requesting user identity"
    ),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    url: str | None = url_option(),
) -> None:
    """Check status of a run or job.

    Args:
        target_id: Identifier of the run or job to inspect.
        format_type: Chosen serialization output format.
        user: Requesting user identity.
        admin: Explicit administrative elevation flag.
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Attempts run status resolution first, falling back to individual job inspection.
    """
    resolved_fmt = resolve_format(format_type)

    async def _status() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            report = await client.get_run_status(
                target_id, user_id=_resolve_user(client, user), elevate=admin
            )
            present_dto(report, resolved_fmt, console=console)
            return
        except Exception:
            pass

        try:
            job = await client.get_job(
                target_id, user_id=_resolve_user(client, user), elevate=admin
            )
            present_dto(job, resolved_fmt, console=console)
        except Exception as e:
            console.print(f"[bold red]Error querying status for '{target_id}':[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_status())


def _print_log_chunk(chunk: LogChunk) -> None:
    """Format and print an individual log chunk to the terminal."""
    if chunk.stream == "stderr":
        console.print(f"[bold red][stderr][/] {chunk.content}", end="")
    elif chunk.stream == "system":
        console.print(f"[cyan][system][/] {chunk.content}", end="")
    else:
        console.print(chunk.content, end="")


async def _stream_live_logs(
    client: LocalClientAdapter, job_id: str, tail: int | None
) -> None:
    """Stream live logs until cancelled."""
    try:
        async for chunk in client.stream_logs(job_id, follow=True, tail=tail):
            _print_log_chunk(chunk)
    except (asyncio.CancelledError, KeyboardInterrupt):
        # User interruption (Ctrl+C) or coroutine cancellation; exit live log streaming cleanly.
        return


@app.command("logs")
def logs_cmd(
    job_id: str = typer.Argument(..., help="Job ID to fetch logs for"),
    follow: bool = typer.Option(
        False, "--follow", "-f", help="Follow stream output in real time"
    ),
    tail: int | None = typer.Option(
        None, "--tail", "-n", help="Number of lines to show from end"
    ),
    url_only: bool = typer.Option(
        False, "--url", help="Print presigned direct download URL instead of fetching"
    ),
    user: str = typer.Option(
        "default", "--user", "-u", help="Requesting user identity"
    ),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    controller_url: str | None = typer.Option(
        None,
        "--controller-url",
        help="Remote Hexaqueue controller URL (or set HEXAQUEUE_CONTROLLER_URL / HEXAQUEUE_URL).",
    ),
) -> None:
    """View stdout and stderr logs for a job.

    Args:
        job_id: Target job identifier.
        follow: Stream chunks asynchronously in real time.
        tail: Number of historical lines to tail.
        url_only: Print preauthenticated direct storage download URL.
        user: Requesting user identity.
        admin: Explicit administrative elevation flag.
        controller_url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Demuxes real-time stdout, stderr, and system log chunks with ANSI fidelity.
        Supports control-plane deference via direct presigned object storage download URLs.
    """

    async def _logs() -> None:
        client = LocalClientAdapter(controller_url=controller_url)
        if url_only:
            dl_url = await client.get_log_download_url(
                job_id, user_id=user, elevate=admin
            )
            console.print(dl_url)
            return

        if follow:
            await _stream_live_logs(client, job_id, tail)
            return

        logs = await client.get_logs(job_id, user_id=user, elevate=admin)
        if not logs:
            console.print(f"[dim]No logs recorded for job '{job_id}'[/]")
            return
        selected = logs[-tail:] if tail is not None and tail > 0 else logs
        for chunk in selected:
            _print_log_chunk(chunk)

    asyncio.run(_logs())


@app.command("cancel")
def cancel_cmd(
    target_id: str = typer.Argument(..., help="Run ID or Job ID to cancel"),
    group: str | None = typer.Option(
        None,
        "--group",
        "-g",
        help="Optional slash-separated group path prefix when cancelling a run subtree",
    ),
    cascade: bool = typer.Option(
        False,
        "--cascade",
        help="Also cancel transitive downstream DAG dependents when cancelling a job",
    ),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Assert explicit administrative elevation for cross-user cancellation",
    ),
    user: str = typer.Option(
        "default",
        "--user",
        "-u",
        help="Requesting user identity",
    ),
    url: str | None = url_option(),
) -> None:
    """Cancel an active pipeline run or individual job, or a run group subtree.

    Args:
        target_id: Identifier of the run or job to cancel.
        group: Optional slash-separated group path prefix within a run.
        cascade: When cancelling a job, also cancel downstream DAG dependents.
        admin: Assert explicit administrative elevation.
        user: Requesting user identity.
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Supports subtree group cancellation via ``--group`` and transitive DAG
        cancellation via ``--cascade`` alongside standard run-then-job lookup.
        Requires explicit ``--admin`` elevation for cross-user mutations.
    """

    async def _cancel() -> None:
        if group is not None and cascade:
            console.print(
                "[bold red]Error:[/] '--group' and '--cascade' cannot be combined."
            )
            raise typer.Exit(code=1)

        client = LocalClientAdapter(controller_url=url)
        if group is not None:
            try:
                segments = parse_group_path(group)
                report = await client.cancel_group(
                    target_id, segments, user_id=user, elevate=admin
                )
                console.print(
                    f"[bold yellow]✓[/] Group '{group}' in run '{report.run_id}' cancelled."
                )
                return
            except Exception as e:
                console.print(
                    f"[bold red]Error cancelling group '{group}' in '{target_id}':[/] {e}"
                )
                raise typer.Exit(code=1) from e

        if cascade:
            try:
                job = await client.cancel_job(
                    target_id, user_id=user, elevate=admin, cascade=True
                )
                console.print(
                    f"[bold yellow]✓[/] Job '{job.id}' and downstream dependents cancelled."
                )
                return
            except Exception as e:
                console.print(f"[bold red]Error cancelling '{target_id}':[/] {e}")
                raise typer.Exit(code=1) from e

        try:
            report = await client.cancel_run(target_id, user_id=user, elevate=admin)
            console.print(f"[bold yellow]✓[/] Run '{report.run_id}' cancelled.")
            return
        except Exception:
            pass

        try:
            job = await client.cancel_job(target_id, user_id=user, elevate=admin)
            console.print(f"[bold yellow]✓[/] Job '{job.id}' cancelled.")
        except Exception as e:
            console.print(f"[bold red]Error cancelling '{target_id}':[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_cancel())


@app.command("hold")
def hold_cmd(
    job_id: str = typer.Argument(..., help="Job ID to place on administrative hold"),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Assert explicit administrative elevation for cross-user hold",
    ),
    user: str = typer.Option(
        "default",
        "--user",
        "-u",
        help="Requesting user identity",
    ),
    url: str | None = url_option(),
) -> None:
    """Place an administrative hold on a pending job.

    Args:
        job_id: Identifier of the pending job to hold.
        admin: Assert explicit administrative elevation.
        user: Requesting user identity.
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Transitions job state to BLOCKED and removes it from the scheduling candidate pool.
        Requires explicit --admin elevation for cross-user mutations.
    """

    async def _hold() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            job = await client.hold_job(job_id, user_id=user, elevate=admin)
            console.print(
                f"[bold yellow]⏸[/] Job '{job.id}' placed on administrative hold."
            )
        except Exception as e:
            console.print(f"[bold red]Error placing hold on job '{job_id}':[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_hold())


@app.command("release")
def release_cmd(
    job_id: str = typer.Argument(
        ..., help="Job ID to release from administrative hold"
    ),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Assert explicit administrative elevation for cross-user release",
    ),
    user: str = typer.Option(
        "default",
        "--user",
        "-u",
        help="Requesting user identity",
    ),
    url: str | None = url_option(),
) -> None:
    """Release an administrative hold on a job back to the queue.

    Args:
        job_id: Identifier of the blocked job to release.
        admin: Assert explicit administrative elevation.
        user: Requesting user identity.
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Transitions job back to PENDING and re-enqueues into the priority scheduler queue.
        Requires explicit --admin elevation for cross-user mutations.
    """

    async def _release() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            job = await client.release_job(job_id, user_id=user, elevate=admin)
            console.print(f"[bold green]▶[/] Job '{job.id}' released from hold.")
        except Exception as e:
            console.print(f"[bold red]Error releasing job '{job_id}':[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_release())


@app.command("stat")
def stat_cmd(
    format_type: str = format_option(),
    user: str = typer.Option(
        "default", "--user", "-u", help="Requesting user identity"
    ),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    url: str | None = url_option(),
) -> None:
    """Display high-level cluster state and backlog statistics.

    Args:
        format_type: Output format (table, json, markdown, plain, rich).
        user: Requesting user identity.
        admin: Explicit administrative elevation flag.
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Provides rapid cluster health and queue backlog telemetry.
    """
    resolved_fmt = resolve_format(format_type)

    async def _stat() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            stats = await client.get_cluster_stats(
                user_id=_resolve_user(client, user), elevate=admin
            )
            present_dto(stats, resolved_fmt, console=console)
        except Exception as e:
            console.print(f"[bold red]Error retrieving cluster stats:[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_stat())


@app.command("nodes")
def nodes_cmd(
    format_type: str = format_option(),
    user: str = typer.Option(
        "default", "--user", "-u", help="Requesting user identity"
    ),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    url: str | None = url_option(),
) -> None:
    """Display compute worker nodes telemetry and accelerator status.

    Args:
        format_type: Output format (table, json, markdown, plain, rich).
        user: Requesting user identity.
        admin: Explicit administrative elevation flag.
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Surfaces real-time hardware telemetry per worker compute node.
    """
    resolved_fmt = resolve_format(format_type)

    async def _nodes() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            nodes = await client.get_nodes(
                user_id=_resolve_user(client, user), elevate=admin
            )
            present_dto(NodesListReport(nodes=nodes), resolved_fmt, console=console)
        except Exception as e:
            console.print(f"[bold red]Error retrieving compute nodes:[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_nodes())


@app.command("quota")
def quota_cmd(
    format_type: str = format_option(),
    user: str = typer.Option(
        "default", "--user", "-u", help="Requesting user identity"
    ),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    url: str | None = url_option(),
) -> None:
    """Inspect hierarchical fair-share tree, historical usage, and quota allowances.

    Args:
        format_type: Output format (table, json, markdown, plain, rich).
        user: Requesting user identity.
        admin: Explicit administrative elevation flag.
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Exposes fair-share tree and quota consumption under active multi-tenant hierarchy.
    """
    resolved_fmt = resolve_format(format_type)

    async def _quota() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            report = await client.get_fairshare_tree(
                requesting_user=user, is_admin=admin
            )
            present_dto(report, resolved_fmt, console=console)
        except Exception as e:
            console.print(f"[bold red]Error querying quota allowances:[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_quota())


@app.command("top")
def top_cmd(
    interval: float = typer.Option(
        1.0, "--interval", "-i", help="Refresh interval in seconds"
    ),
    once: bool = typer.Option(
        False, "--once", "-1", help="Print dashboard once and exit"
    ),
    user: str = typer.Option(
        "default", "--user", "-u", help="Requesting user identity"
    ),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    url: str | None = url_option(),
) -> None:
    """Interactive live cluster and queue monitoring dashboard.

    Args:
        interval: Refresh period in seconds for live loop.
        once: Print static dashboard snapshot and exit immediately.
        user: Requesting user identity.
        admin: Explicit administrative elevation flag.
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Composes cluster summary, node telemetry, and top running/queued jobs into a reactive view.
    """
    presenter = CliPresenter(console=console)

    async def _top() -> None:
        client = LocalClientAdapter(controller_url=url)
        if once:
            stats = await client.get_cluster_stats(
                user_id=_resolve_user(client, user), elevate=admin
            )
            nodes = await client.get_nodes(
                user_id=_resolve_user(client, user), elevate=admin
            )
            jobs = await client.list_jobs(user_id=user, elevate=admin)
            present_dto(
                ClusterTopReport(stats=stats, nodes=nodes, jobs=jobs),
                "rich",
                console=console,
            )
            return

        stats = await client.get_cluster_stats(user_id=user, elevate=admin)
        nodes = await client.get_nodes(user_id=user, elevate=admin)
        jobs = await client.list_jobs(user_id=user, elevate=admin)
        dashboard = presenter.build_top_dashboard(stats, nodes, jobs)

        refresh_rate = max(1, int(1.0 / max(interval, 0.1)))
        try:
            with Live(
                dashboard, console=console, refresh_per_second=refresh_rate
            ) as live:
                while True:
                    await asyncio.sleep(interval)
                    stats = await client.get_cluster_stats(
                        user_id=_resolve_user(client, user), elevate=admin
                    )
                    nodes = await client.get_nodes(
                        user_id=_resolve_user(client, user), elevate=admin
                    )
                    jobs = await client.list_jobs(user_id=user, elevate=admin)
                    live.update(presenter.build_top_dashboard(stats, nodes, jobs))
        except (asyncio.CancelledError, KeyboardInterrupt):
            pass

    asyncio.run(_top())


def _extract_job_owner(job: Any) -> str:
    """Extract owner identity from job tags or user attribute."""
    for tag in getattr(job, "tags", []):
        if tag.startswith("owner:"):
            return tag.split(":", 1)[1]
    if getattr(job, "user", "default") != "default":
        return job.user
    return getattr(job, "env", {}).get("HEXAQUEUE_OWNER", "default")


@app.command("exec")
def exec_cmd(
    job_id: str = typer.Argument(..., help="Job ID to execute command in"),
    command: list[str] = typer.Argument(
        ..., help="Command vector to run inside job environment"
    ),
    user: str = typer.Option("default", "--user", "-u", help="Requesting username"),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    url: str | None = url_option(),
) -> None:
    """Spawn an interactive PTY session inside a running job environment.

    Args:
        job_id: Target running job identifier.
        command: Command vector to execute in terminal PTY.
        user: Requesting user identity for RBAC validation.
        admin: Whether explicit administrative elevation is requested.
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Connects local terminal to remote worker PTY master bridge with RBAC authorization.
    """

    async def _exec() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            job = await client.get_job(job_id, user_id=user, elevate=admin)
            job_owner = _extract_job_owner(job)
            roles = ["operator"] if admin else []
            request = PtySessionRequest(
                session_id=f"pty-{uuid4().hex[:8]}",
                job_id=job_id,
                user_id=user,
                roles=roles,
                command=command,
            )
            session_info = await client.create_pty_session(request, job_owner=job_owner)
            console.print(
                f"[bold green]✓[/] Attached PTY session '{session_info.session_id}' "
                f"to job '{job_id}' (pid: {session_info.pid})"
            )
        except Exception as e:
            console.print(
                f"[bold red]Error launching PTY session for '{job_id}':[/] {e}"
            )
            raise typer.Exit(code=1) from e

    asyncio.run(_exec())


@app.command("attach")
def attach_cmd(
    job_id: str = typer.Argument(..., help="Job ID to attach interactive shell to"),
    user: str = typer.Option("default", "--user", "-u", help="Requesting username"),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    url: str | None = url_option(),
) -> None:
    """Attach an interactive bash shell to a running job.

    Args:
        job_id: Target running job identifier.
        user: Requesting user identity for RBAC validation.
        admin: Whether explicit administrative elevation is requested.
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Convenience alias launching an interactive bash terminal inside the target job.
    """

    async def _attach() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            job = await client.get_job(job_id, user_id=user, elevate=admin)
            job_owner = _extract_job_owner(job)
            roles = ["operator"] if admin else []
            request = PtySessionRequest(
                session_id=f"pty-{uuid4().hex[:8]}",
                job_id=job_id,
                user_id=user,
                roles=roles,
                command=["/bin/bash"],
            )
            session_info = await client.create_pty_session(request, job_owner=job_owner)
            console.print(
                f"[bold green]✓[/] Attached shell session '{session_info.session_id}' "
                f"to job '{job_id}' (pid: {session_info.pid})"
            )
        except Exception as e:
            console.print(f"[bold red]Error attaching to job '{job_id}':[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_attach())


@app.command("why")
def why_cmd(
    job_id: str = typer.Argument(..., help="Job ID to explain"),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    user: str = typer.Option("default", "--user", "-u", help="Requesting username"),
    url: str | None = url_option(),
) -> None:
    """Explain why a job is currently waiting in the queue."""

    async def _why() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            report = await client.explain_job(
                job_id, requesting_user=user, is_admin=admin
            )
            present_dto(report, "why", console=console)
        except Exception as e:
            console.print(
                f"[bold red]Error querying explanation for '{job_id}':[/] {e}"
            )
            raise typer.Exit(code=1) from e

    asyncio.run(_why())


@app.command("explain")
def explain_cmd(
    job_id: str = typer.Argument(..., help="Job ID to explain"),
    format_type: str = format_option(),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    user: str = typer.Option("default", "--user", "-u", help="Requesting username"),
    url: str | None = url_option(),
) -> None:
    """Display rich priority math and resource blocker breakdown for a job."""
    resolved_fmt = resolve_format(format_type)

    async def _explain() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            report = await client.explain_job(
                job_id, requesting_user=user, is_admin=admin
            )
            present_dto(report, resolved_fmt, console=console)
        except Exception as e:
            console.print(f"[bold red]Error explaining job '{job_id}':[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_explain())


@app.command("fairshare")
def fairshare_cmd(
    format_type: str = format_option(),
    admin: bool = typer.Option(
        False, "--admin", help="Assert explicit administrative elevation"
    ),
    user: str = typer.Option("default", "--user", "-u", help="Requesting username"),
    url: str | None = url_option(),
) -> None:
    """Inspect hierarchical fair-share tree, historical usage, and decay factors."""
    resolved_fmt = resolve_format(format_type)

    async def _fairshare() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            report = await client.get_fairshare_tree(
                requesting_user=user, is_admin=admin
            )
            present_dto(report, resolved_fmt, console=console)
        except Exception as e:
            console.print(f"[bold red]Error querying fair-share tree:[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_fairshare())


__all__ = [
    "app",
]
