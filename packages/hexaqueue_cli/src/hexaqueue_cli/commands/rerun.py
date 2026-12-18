"""CLI commands for rerunning failed or completed jobs and pipeline runs.

Notes/Architectural Intent:
    Exposes ``hq rerun job <job_id>`` and ``hq rerun run <run_id> [--failed-only]``
    using the unified ``LocalClientAdapter`` CQRS pipeline so local and remote
    controllers share identical RBAC and presentation behavior.
"""

import asyncio

import typer
from rich.console import Console

from hexaqueue_cli.adapters.local import LocalClientAdapter
from hexaqueue_cli.adapters.presenters import present_dto
from hexaqueue_cli.infra.options import format_option, resolve_format, url_option

app = typer.Typer(
    help="Rerun failed or completed jobs and pipeline runs.",
    no_args_is_help=True,
)
console = Console()


@app.command("job")
def rerun_job_cmd(
    job_id: str = typer.Argument(..., help="Job ID to rerun"),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Assert explicit administrative elevation for cross-user rerun",
    ),
    user: str = typer.Option(
        "default",
        "--user",
        "-u",
        help="Requesting user identity",
    ),
    format_type: str = format_option(),
    url: str | None = url_option(),
) -> None:
    """Re-enqueue an individual terminal or blocked job.

    Args:
        job_id: Unique job identifier.
        admin: Explicit administrative elevation.
        user: Requesting user identity.
        format_type: Output format (table, json, yaml, etc.).
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Clones the original JobSpec while resetting execution state and
        incrementing ``retry_count`` without resubmitting the entire run.
    """
    resolved_fmt = resolve_format(format_type)

    async def _rerun() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            job = await client.rerun_job(job_id, user_id=user, elevate=admin)
            if resolved_fmt in ("table", "rich"):
                console.print(
                    f"[bold green]✓[/] Job '[bold cyan]{job.id}[/]' re-enqueued "
                    f"(attempt {job.retry_count + 1})."
                )
            else:
                present_dto(job, resolved_fmt, console=console)
        except Exception as e:
            console.print(f"[bold red]Error rerunning job '{job_id}':[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_rerun())


@app.command("run")
def rerun_run_cmd(
    run_id: str = typer.Argument(..., help="Run ID to rerun"),
    failed_only: bool = typer.Option(
        False,
        "--failed-only",
        help="Only rerun failed, timed-out, cancelled, or blocked jobs",
    ),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Assert explicit administrative elevation for cross-user rerun",
    ),
    user: str = typer.Option(
        "default",
        "--user",
        "-u",
        help="Requesting user identity",
    ),
    format_type: str = format_option(),
    url: str | None = url_option(),
) -> None:
    """Re-enqueue failed or all jobs within an existing pipeline run.

    Args:
        run_id: Pipeline run identifier.
        failed_only: When True, rerun only failed/timed-out/cancelled/blocked jobs.
        admin: Explicit administrative elevation.
        user: Requesting user identity.
        format_type: Output format (table, json, yaml, etc.).
        url: Optional remote controller base URL.

    Notes/Architectural Intent:
        Preserves run identity and DAG dependencies so aggregate run status
        and GitHub commit status callbacks are re-evaluated once retried jobs
        complete.
    """
    resolved_fmt = resolve_format(format_type)

    async def _rerun() -> None:
        client = LocalClientAdapter(controller_url=url)
        try:
            report = await client.rerun_run(
                run_id, failed_only=failed_only, user_id=user, elevate=admin
            )
            if resolved_fmt in ("table", "rich"):
                scope = "failed jobs in run" if failed_only else "run"
                console.print(
                    f"[bold green]✓[/] Re-enqueued {scope} '[bold cyan]{report.run_id}[/]' "
                    f"(pending={report.pending_jobs}, total={report.total_jobs})."
                )
            else:
                present_dto(report, resolved_fmt, console=console)
        except Exception as e:
            console.print(f"[bold red]Error rerunning run '{run_id}':[/] {e}")
            raise typer.Exit(code=1) from e

    asyncio.run(_rerun())


__all__ = [
    "app",
    "rerun_job_cmd",
    "rerun_run_cmd",
]
