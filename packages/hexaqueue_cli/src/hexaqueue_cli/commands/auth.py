"""Authentication and credential management CLI commands.

Notes/Architectural Intent:
    Prompts interactively with hidden input for both current and confirmed new
    passwords, wrapping credentials in SecretStr so plaintext values never
    appear in CLI flags or logs.
"""

from __future__ import annotations

from typing import Annotated

import httpx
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


def _normalize_auth_base_url(raw_url: str) -> str:
    """Strip trailing UI path suffixes (/dashboard/ui, /dashboard) for auth endpoints."""
    cleaned = raw_url.strip().rstrip("/")
    for suffix in ("/dashboard/ui", "/dashboard"):
        if cleaned.endswith(suffix):
            return cleaned[: -len(suffix)]
    return cleaned


def _verify_token_against_server(
    base_url: str,
    token: str,
    user_id: str,
) -> str:
    """Verify a bearer/admin token against /dashboard/auth/me, /auth/me, or /v1/stats."""
    auth_base = _normalize_auth_base_url(base_url)
    with httpx.Client(timeout=10.0) as client:
        for me_path in ("/dashboard/auth/me", "/auth/me"):
            me_resp = client.get(
                f"{auth_base}{me_path}",
                headers={"Authorization": f"Bearer {token}"},
            )
            if me_resp.status_code == 200:
                data = me_resp.json()
                if isinstance(data, dict) and data.get("user_id"):
                    return str(data["user_id"])
                return user_id

        stats_resp = client.get(
            f"{auth_base}/v1/stats",
            headers={
                "X-Hexaqueue-Admin-Token": token,
                "X-Hexaqueue-Elevate": "true",
                "X-Hexaqueue-User": user_id,
            },
        )
        if stats_resp.status_code == 200:
            return user_id

    msg = f"Authentication rejected by server at {auth_base}."
    raise RuntimeError(msg)


def _authenticate_with_password(
    base_url: str,
    username: str,
    password: str,
) -> tuple[str, str]:
    """Authenticate username/password against Dashboard /dashboard/auth/login."""
    auth_base = _normalize_auth_base_url(base_url)
    resp: httpx.Response | None = None
    with httpx.Client(timeout=10.0) as client:
        for login_path in ("/dashboard/auth/login", "/auth/login"):
            candidate = client.post(
                f"{auth_base}{login_path}",
                json={"username": username, "password": password},
            )
            resp = candidate
            if candidate.status_code != 404:
                break
    if resp is None:
        msg = f"No response from server at {auth_base}."
        raise RuntimeError(msg)
    if resp.status_code != 200:
        detail = resp.text[:200]
        try:
            payload = resp.json()
            if isinstance(payload, dict) and "detail" in payload:
                detail = str(payload["detail"])
        except ValueError:
            # Non-JSON error body (e.g. HTML 404); keep truncated resp.text.
            detail = resp.text[:200]
        msg = f"Login failed (HTTP {resp.status_code}): {detail}"
        raise RuntimeError(msg)
    data = resp.json()
    access_token = (
        str(data.get("access_token") or "").strip() if isinstance(data, dict) else ""
    )
    verified_user = (
        str(data.get("user_id") or username).strip()
        if isinstance(data, dict)
        else username
    )
    if not access_token:
        msg = "Server did not issue an access_token."
        raise RuntimeError(msg)
    return verified_user, access_token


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
            "--url",
            help="Remote controller or dashboard URL (creates or updates context)",
        ),
    ] = None,
    user: Annotated[
        str,
        typer.Option("--user", "-u", help="Hexaqueue principal username"),
    ] = "default",
    token: Annotated[
        str | None,
        typer.Option(
            "--token", help="Bearer/admin token (omit to authenticate interactively)"
        ),
    ] = None,
    prompt_token: Annotated[
        bool,
        typer.Option(
            "--prompt-token/--no-prompt-token",
            help="Prompt interactively for a bearer/admin token instead of username/password",
        ),
    ] = False,
    verify: Annotated[
        bool,
        typer.Option(
            "--verify/--no-verify",
            help="Verify credentials against the remote server before saving",
        ),
    ] = True,
    use: Annotated[
        bool,
        typer.Option("--use/--no-use", help="Activate this context after login"),
    ] = True,
) -> None:
    """Authenticate and bind workstation CLI credentials to a Hexaqueue cluster context.

    Args:
        cluster: Named cluster context to update or create.
        url: Controller or dashboard URL when creating or updating a context.
        user: Hexaqueue principal ID to authenticate as.
        token: Optional bearer/admin token (wrapped in SecretStr).
        prompt_token: Prompt for a token instead of username/password.
        verify: Verify credentials against the remote server before saving.
        use: Whether to set this context active.
    """
    store = get_default_context_store()
    cfg = store.load()
    ctx_name = (cluster or cfg.active_context or "default").strip()
    existing = cfg.contexts.get(ctx_name)
    resolved_url = (url or (existing.controller_url if existing else "")).strip()
    if not resolved_url:
        console.print(
            f"[red]Error:[/red] Context '{ctx_name}' has no controller URL. Pass --url <url>."
        )
        raise typer.Exit(code=1)

    normalized_base = _normalize_auth_base_url(resolved_url)
    verified_user = user
    effective_token: SecretStr | None = None
    auth_type = "token"

    if token is not None or prompt_token:
        raw_tok = (
            token.strip()
            if token is not None
            else typer.prompt("Cluster token", hide_input=True).strip()
        )
        if not raw_tok:
            console.print("[red]Error:[/red] Token cannot be empty.")
            raise typer.Exit(code=1)
        if verify:
            try:
                verified_user = _verify_token_against_server(
                    normalized_base, raw_tok, user
                )
            except (httpx.HTTPError, RuntimeError, ValueError) as exc:
                console.print(f"[red]Error:[/red] {exc}")
                raise typer.Exit(code=1) from exc
        effective_token = SecretStr(raw_tok)
    else:
        login_user = (typer.prompt("Username") if user == "default" else user).strip()
        if not login_user or login_user == "default":
            console.print("[red]Error:[/red] A valid username is required to log in.")
            raise typer.Exit(code=1)
        password = typer.prompt("Password", hide_input=True)
        try:
            verified_user, jwt_token = _authenticate_with_password(
                normalized_base, login_user, password
            )
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            console.print(f"[red]Error:[/red] {exc}")
            raise typer.Exit(code=1) from exc
        effective_token = SecretStr(jwt_token)
        auth_type = "jwt"

    ctx = ClusterContext(
        name=ctx_name,
        controller_url=normalized_base,
        user_id=verified_user,
        auth_type=auth_type,
        token=effective_token,
        dashboard_url=normalized_base,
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
