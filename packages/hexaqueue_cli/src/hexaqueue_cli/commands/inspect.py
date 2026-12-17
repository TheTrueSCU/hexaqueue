"""Interactive PTY execution, attachment, and scheduler explainability commands."""

import asyncio
from typing import Any
from uuid import uuid4

import typer
from rich.console import Console

from hexaqueue_cli.adapters.local import LocalClientAdapter
from hexaqueue_cli.adapters.presenters import present_dto
from hexaqueue_cli.infra.options import format_option, resolve_format, url_option
from hexaqueue_worker.domain.pty import PtySessionRequest

console = Console()


def register_inspect_commands(app: typer.Typer) -> None:
    """Register exec, attach, why, explain, and fairshare commands on root app."""
    app.command("exec")(exec_cmd)
    app.command("attach")(attach_cmd)
    app.command("why")(why_cmd)
    app.command("explain")(explain_cmd)
    app.command("fairshare")(fairshare_cmd)


def _extract_job_owner(job: Any) -> str:
    """Extract owner identity from job tags or user attribute."""
    for tag in getattr(job, "tags", []):
        if tag.startswith("owner:"):
            return tag.split(":", 1)[1]
    if getattr(job, "user", "default") != "default":
        return job.user
    return getattr(job, "env", {}).get("HEXAQUEUE_OWNER", "default")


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
