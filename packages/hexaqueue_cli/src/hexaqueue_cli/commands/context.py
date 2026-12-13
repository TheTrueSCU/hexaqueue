"""CLI subcommand group for managing multi-cluster workstation contexts.

Notes/Architectural Intent:
    Provides ``hq context {list,use,add,remove,current}`` backed by
    ``TomlContextStoreAdapter`` (``~/.config/hexaqueue/contexts.toml`` with 0600
    permissions) so developer laptops can switch cleanly between local and remote
    Hexaqueue clusters without exporting environment variables manually.
"""

from __future__ import annotations

from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from hexaqueue_cli.adapters.context_store import get_default_context_store
from hexaqueue_cli.domain.contexts import ClusterContext

app = typer.Typer(
    name="context",
    help="Manage named remote Hexaqueue cluster contexts",
    no_args_is_help=True,
)
console = Console()


@app.command("list")
def list_contexts_cmd() -> None:
    """List saved cluster contexts and highlight the active selection."""
    store = get_default_context_store()
    cfg = store.load()
    if not cfg.contexts:
        console.print(
            "[dim]No cluster contexts configured. Use 'hq context add' or 'hq auth login'.[/]"
        )
        return

    table = Table(title="Hexaqueue Cluster Contexts", show_lines=False)
    table.add_column("Active", justify="center", style="bold green")
    table.add_column("Name", style="bold cyan")
    table.add_column("Controller URL")
    table.add_column("User ID")
    table.add_column("Auth")

    for name in sorted(cfg.contexts):
        ctx = cfg.contexts[name]
        marker = "*" if cfg.active_context == name else ""
        auth_label = (
            f"{ctx.auth_type} (token)" if ctx.token is not None else ctx.auth_type
        )
        table.add_row(marker, ctx.name, ctx.controller_url, ctx.user_id, auth_label)
    console.print(table)


@app.command("use")
def use_context_cmd(
    name: Annotated[
        str,
        typer.Argument(
            help="Context name to activate, or 'local' to clear the active remote context"
        ),
    ],
) -> None:
    """Select the active cluster context (or 'local' for in-process mode)."""
    store = get_default_context_store()
    target = name.strip()
    if target == "local":
        store.set_active_context(None)
        console.print("[green]Switched to local in-process mode.[/green]")
        return

    try:
        store.set_active_context(target)
    except KeyError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Active context set to '[bold cyan]{target}[/]'.[/green]")


@app.command("add")
def add_context_cmd(
    name: Annotated[str, typer.Argument(help="Unique context name (e.g. 'oci-prod')")],
    url: Annotated[
        str,
        typer.Option(
            "--url", help="Remote controller base URL (e.g. Tailscale Serve HTTPS URL)"
        ),
    ],
    user: Annotated[
        str,
        typer.Option(
            "--user", "-u", help="Default Hexaqueue principal ID for this context"
        ),
    ] = "default",
    dashboard_url: Annotated[
        str | None,
        typer.Option("--dashboard-url", help="Optional companion dashboard URL"),
    ] = None,
    use: Annotated[
        bool,
        typer.Option("--use/--no-use", help="Activate this context immediately"),
    ] = True,
) -> None:
    """Add or update a named cluster context."""
    store = get_default_context_store()
    existing = store.get_context(name.strip())
    ctx = ClusterContext(
        name=name,
        controller_url=url,
        user_id=user,
        auth_type=existing.auth_type if existing else "token",
        token=existing.token if existing else None,
        dashboard_url=dashboard_url or (existing.dashboard_url if existing else None),
    )
    store.set_context(ctx, activate=use)
    status_suffix = " (active)" if use else ""
    console.print(
        f"[green]Saved context '[bold cyan]{ctx.name}[/]' -> {ctx.controller_url}{status_suffix}[/green]"
    )


@app.command("remove")
def remove_context_cmd(
    name: Annotated[str, typer.Argument(help="Context name to remove")],
) -> None:
    """Delete a saved cluster context."""
    store = get_default_context_store()
    removed = store.remove_context(name.strip())
    if not removed:
        console.print(f"[red]Error:[/red] Context '{name}' not found.")
        raise typer.Exit(code=1)
    console.print(f"[green]Removed context '{name}'.[/green]")


@app.command("current")
def current_context_cmd() -> None:
    """Display the currently active cluster context."""
    store = get_default_context_store()
    cfg = store.load()
    active = cfg.get_active()
    if active is None:
        console.print("local (no active remote context)")
        return
    console.print(f"{active.name} ({active.controller_url}, user={active.user_id})")


__all__ = [
    "add_context_cmd",
    "app",
    "current_context_cmd",
    "list_contexts_cmd",
    "remove_context_cmd",
    "use_context_cmd",
]
