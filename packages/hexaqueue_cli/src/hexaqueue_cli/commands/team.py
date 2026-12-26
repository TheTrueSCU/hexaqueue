"""CLI subcommand group for managing first-class teams and memberships (#383)."""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

from hexaqueue_cli.domain.session import resolve_active_context
from hexaqueue_client import (
    ClientConfig,
    ClientResponseError,
    HexaqueueClientError,
    HttpHexaqueueClient,
)

app = typer.Typer(
    name="team",
    help="Manage teams, M:N memberships, and per-team lead roles",
    no_args_is_help=True,
)
console = Console()


def _build_client(
    context: str | None, url: str | None, admin: bool
) -> HttpHexaqueueClient:
    """Construct a configured ``HttpHexaqueueClient`` from active CLI context."""
    active_ctx = resolve_active_context(context)
    resolved_url = (
        url.rstrip("/")
        if url
        else (active_ctx.controller_url if active_ctx is not None else None)
    )
    if not resolved_url:
        console.print(
            "[bold red]Error:[/] No controller URL resolved. Run 'hq auth login' or pass --url."
        )
        raise typer.Exit(code=1)
    token = (
        active_ctx.token.get_secret_value()
        if active_ctx is not None and active_ctx.token is not None
        else None
    )
    user_id = active_ctx.user_id if active_ctx is not None else None
    return HttpHexaqueueClient(
        ClientConfig(
            base_url=resolved_url,
            api_token=token,
            user_id=user_id,
            elevate=admin,
            timeout_seconds=15.0,
        )
    )


def _handle_client_error(exc: HexaqueueClientError) -> None:
    """Render a client error consistently and exit non-zero."""
    if isinstance(exc, ClientResponseError):
        console.print(f"[bold red]Error {exc.status_code}:[/] {exc.message}")
    else:
        console.print(f"[bold red]Error:[/] {exc}")
    raise typer.Exit(code=1)


@app.command("list")
def list_teams_cmd(
    context: str | None = typer.Option(None, "--context", "-c"),
    url: str | None = typer.Option(None, "--url", "-u"),
    admin: bool = typer.Option(False, "--admin"),
) -> None:
    """List teams accessible to the current user (all teams with --admin)."""
    try:
        with _build_client(context, url, admin) as client:
            teams = client.list_teams()
    except HexaqueueClientError as exc:
        _handle_client_error(exc)
        return
    table = Table(title="Teams")
    table.add_column("Team ID", style="cyan")
    table.add_column("Name")
    table.add_column("Description")
    for team in teams:
        table.add_row(
            str(team.get("team_id", "")),
            str(team.get("name", "")),
            str(team.get("description", "")),
        )
    console.print(table)


@app.command("show")
def show_team_cmd(
    team_id: str = typer.Argument(..., help="Team ID to inspect"),
    context: str | None = typer.Option(None, "--context", "-c"),
    url: str | None = typer.Option(None, "--url", "-u"),
    admin: bool = typer.Option(False, "--admin"),
) -> None:
    """Show team metadata and member list."""
    try:
        with _build_client(context, url, admin) as client:
            data = client.get_team(team_id)
    except HexaqueueClientError as exc:
        _handle_client_error(exc)
        return
    team_raw = data.get("team", {})
    team = team_raw if isinstance(team_raw, dict) else {}
    members_raw = data.get("members", [])
    members = members_raw if isinstance(members_raw, list) else []
    console.print(f"[bold cyan]{team.get('team_id')}[/] — {team.get('name')}")
    if team.get("description"):
        console.print(f"[dim]{team['description']}[/dim]")
    table = Table(title="Members")
    table.add_column("Principal", style="green")
    table.add_column("Role")
    for member in members:
        if isinstance(member, dict):
            table.add_row(
                str(member.get("principal_id", "")),
                str(member.get("role", "")),
            )
    console.print(table)


@app.command("create")
def create_team_cmd(
    team_id: str = typer.Argument(..., help="Unique team slug ID"),
    name: str = typer.Option(..., "--name", help="Human-readable team name"),
    description: str = typer.Option("", "--description", help="Optional description"),
    context: str | None = typer.Option(None, "--context", "-c"),
    url: str | None = typer.Option(None, "--url", "-u"),
) -> None:
    """Create a team (requires admin/operator privileges)."""
    try:
        with _build_client(context, url, admin=True) as client:
            client.create_team(team_id, name=name, description=description)
    except HexaqueueClientError as exc:
        _handle_client_error(exc)
        return
    console.print(f"[bold green]✓[/] Created team [cyan]{team_id}[/] ({name}).")


@app.command("delete")
def delete_team_cmd(
    team_id: str = typer.Argument(..., help="Team ID to delete"),
    context: str | None = typer.Option(None, "--context", "-c"),
    url: str | None = typer.Option(None, "--url", "-u"),
) -> None:
    """Delete a team and its memberships (requires admin/operator privileges)."""
    try:
        with _build_client(context, url, admin=True) as client:
            client.delete_team(team_id)
    except HexaqueueClientError as exc:
        _handle_client_error(exc)
        return
    console.print(f"[bold green]✓[/] Deleted team [cyan]{team_id}[/].")


@app.command("add-member")
def add_member_cmd(
    team_id: str = typer.Argument(..., help="Target team ID"),
    principal_id: str = typer.Argument(..., help="Principal ID to add/update"),
    role: str = typer.Option(
        "member", "--role", help="Per-team role: 'member' or 'lead'"
    ),
    context: str | None = typer.Option(None, "--context", "-c"),
    url: str | None = typer.Option(None, "--url", "-u"),
    admin: bool = typer.Option(False, "--admin"),
) -> None:
    """Add a member to a team or update their per-team role."""
    norm_role = role.strip().lower()
    if norm_role not in {"lead", "member"}:
        console.print("[bold red]Error:[/] --role must be 'lead' or 'member'.")
        raise typer.Exit(code=1)
    try:
        with _build_client(context, url, admin) as client:
            client.set_team_member(team_id, principal_id, role=norm_role)
    except HexaqueueClientError as exc:
        _handle_client_error(exc)
        return
    console.print(
        f"[bold green]✓[/] Set [cyan]{principal_id}[/] as [bold]{norm_role}[/] in team [cyan]{team_id}[/]."
    )


@app.command("remove-member")
def remove_member_cmd(
    team_id: str = typer.Argument(..., help="Target team ID"),
    principal_id: str = typer.Argument(..., help="Principal ID to remove"),
    context: str | None = typer.Option(None, "--context", "-c"),
    url: str | None = typer.Option(None, "--url", "-u"),
    admin: bool = typer.Option(False, "--admin"),
) -> None:
    """Remove a member from a team."""
    try:
        with _build_client(context, url, admin) as client:
            client.remove_team_member(team_id, principal_id)
    except HexaqueueClientError as exc:
        _handle_client_error(exc)
        return
    console.print(
        f"[bold green]✓[/] Removed [cyan]{principal_id}[/] from team [cyan]{team_id}[/]."
    )


__all__ = ["app"]
