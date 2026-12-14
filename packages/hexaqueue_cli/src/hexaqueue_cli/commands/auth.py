"""Authentication and credential management CLI commands.

Notes/Architectural Intent:
    Prompts interactively with hidden input for both current and confirmed new
    passwords, wrapping credentials in SecretStr so plaintext values never
    appear in CLI flags or logs.
"""

from __future__ import annotations

from typing import Annotated

import typer
from pydantic import SecretStr
from rich.console import Console

from hexaqueue_cli.adapters.auth_rotation import rotate_dashboard_password
from hexaqueue_cli.adapters.context_store import get_default_context_store
from hexaqueue_cli.domain.contexts import ClusterContext

app = typer.Typer(
    name="auth",
    help="Dashboard authentication and credential management",
    no_args_is_help=True,
)
console = Console()


@app.command("rotate-password")
def rotate_password(
    username: Annotated[
        str,
        typer.Option("--user", "-u", help="Principal username to rotate"),
    ] = "rjdw",
    dashboard_url: Annotated[
        str | None,
        typer.Option(
            "--url", help="Dashboard base URL (defaults to HEXAQUEUE_DASHBOARD_URL)"
        ),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline", help="Bypass HTTP and update Oracle ADB / SQLite directly"
        ),
    ] = False,
) -> None:
    """Verify existing password and rotate to a confirmed new password.

    Args:
        username: Target RBAC principal username.
        dashboard_url: Optional dashboard HTTP endpoint override.
        offline: Skip HTTP and write directly to configured ADB/SQLite store.
    """
    current_secret = SecretStr(typer.prompt("Current password", hide_input=True))
    new_secret = SecretStr(
        typer.prompt("New password", hide_input=True, confirmation_prompt=True)
    )
    try:
        result = rotate_dashboard_password(
            username=username,
            current_secret=current_secret,
            new_secret=new_secret,
            dashboard_url=dashboard_url,
            offline=offline,
        )
    except (RuntimeError, ValueError) as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(f"[green]{result}[/green]")


@app.command("login")
def login_cmd(
    cluster: Annotated[
        str | None,
        typer.Option(
            "--cluster",
            "-c",
            help="Target context name (defaults to active or 'default')",
        ),
    ] = None,
    url: Annotated[
        str | None,
        typer.Option(
            "--url", help="Remote controller URL (creates or updates context)"
        ),
    ] = None,
    user: Annotated[
        str,
        typer.Option("--user", "-u", help="Hexaqueue principal username to bind"),
    ] = "default",
    token: Annotated[
        str | None,
        typer.Option(
            "--token", help="Bearer/admin token (omit to enter interactively)"
        ),
    ] = None,
    prompt_token: Annotated[
        bool,
        typer.Option(
            "--prompt-token/--no-prompt-token", help="Prompt interactively for token"
        ),
    ] = False,
    use: Annotated[
        bool,
        typer.Option("--use/--no-use", help="Activate this context after login"),
    ] = True,
) -> None:
    """Bind workstation CLI credentials to a Hexaqueue cluster context.

    Args:
        cluster: Named cluster context to update or create.
        url: Controller URL when creating or updating a context.
        user: Hexaqueue principal ID to associate with the context.
        token: Optional bearer/admin token (wrapped in SecretStr).
        prompt_token: Prompt with hidden input when ``--token`` is not passed.
        use: Whether to set this context active.
    """
    store = get_default_context_store()
    cfg = store.load()
    ctx_name = (cluster or cfg.active_context or "default").strip()
    existing = cfg.contexts.get(ctx_name)
    resolved_url = (url or (existing.controller_url if existing else "")).strip()
    if not resolved_url:
        console.print(
            f"[red]Error:[/red] Context '{ctx_name}' has no controller URL. Pass --url <controller_url>."
        )
        raise typer.Exit(code=1)

    effective_token: SecretStr | None = existing.token if existing else None
    if token is not None:
        cleaned_tok = token.strip()
        effective_token = SecretStr(cleaned_tok) if cleaned_tok else None
    elif prompt_token:
        entered = typer.prompt(
            "Cluster token (leave blank for none)", default="", hide_input=True
        )
        effective_token = SecretStr(entered.strip()) if entered.strip() else None

    ctx = ClusterContext(
        name=ctx_name,
        controller_url=resolved_url,
        user_id=user,
        auth_type="token" if effective_token is not None else "none",
        token=effective_token,
        dashboard_url=existing.dashboard_url if existing else None,
    )
    store.set_context(ctx, activate=use)
    console.print(
        f"[green]Authenticated context '[bold cyan]{ctx.name}[/]' as '[bold]{ctx.user_id}[/]' ({ctx.controller_url}).[/green]"
    )


@app.command("whoami")
def whoami_cmd(
    cluster: Annotated[
        str | None,
        typer.Option("--cluster", "-c", help="Inspect a specific saved context"),
    ] = None,
) -> None:
    """Show the active (or specified) cluster context and bound Hexaqueue identity."""
    store = get_default_context_store()
    cfg = store.load()
    target_name = cluster.strip() if cluster else cfg.active_context
    if not target_name:
        console.print("context: local (in-process)\nuser: default\nauth: none")
        return
    ctx = cfg.contexts.get(target_name)
    if ctx is None:
        console.print(f"[red]Error:[/red] Context '{target_name}' not found.")
        raise typer.Exit(code=1)
    has_token = "configured" if ctx.token is not None else "none"
    console.print(
        f"context: {ctx.name}\ncontroller: {ctx.controller_url}\nuser: {ctx.user_id}\ntoken: {has_token}"
    )


@app.command("logout")
def logout_cmd(
    cluster: Annotated[
        str | None,
        typer.Option("--cluster", "-c", help="Context name to clear credentials from"),
    ] = None,
) -> None:
    """Clear stored credentials from a cluster context."""
    store = get_default_context_store()
    cfg = store.load()
    target_name = cluster.strip() if cluster else cfg.active_context
    if not target_name or target_name not in cfg.contexts:
        console.print("[yellow]No active cluster context to log out from.[/yellow]")
        return
    existing = cfg.contexts[target_name]
    updated = existing.model_copy(update={"token": None, "auth_type": "none"})
    store.set_context(updated, activate=False)
    console.print(f"[green]Cleared credentials for context '{target_name}'.[/green]")


__all__ = [
    "app",
    "login_cmd",
    "logout_cmd",
    "rotate_password",
    "whoami_cmd",
]
