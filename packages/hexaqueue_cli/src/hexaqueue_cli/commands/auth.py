"""Authentication and credential management CLI commands.

Notes/Architectural Intent:
    Prompts interactively with hidden input for both current and confirmed new
    passwords, wrapping credentials in SecretStr so plaintext values never
    appear in CLI flags or logs.
"""

from __future__ import annotations

import json
import platform
import socket
from typing import Annotated, Any

import httpx
import typer
from hexastack_core.adapters.logging import get_logger
from pydantic import SecretStr
from rich.console import Console

from hexaqueue_cli.adapters.auth_rotation import rotate_dashboard_password
from hexaqueue_cli.adapters.context_store import get_default_context_store
from hexaqueue_cli.domain.contexts import ClusterContext
from hexaqueue_core.domain.rbac import AuthzContext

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
    *,
    device_label: str | None = None,
    os_name: str | None = None,
) -> tuple[str, str]:
    """Authenticate username/password against Dashboard /dashboard/auth/login."""
    auth_base = _normalize_auth_base_url(base_url)
    payload_body: dict[str, str] = {"username": username, "password": password}
    if device_label:
        payload_body["device_label"] = device_label
    if os_name:
        payload_body["os_name"] = os_name
    resp: httpx.Response | None = None
    with httpx.Client(timeout=10.0) as client:
        for login_path in ("/dashboard/auth/login", "/auth/login"):
            candidate = client.post(
                f"{auth_base}{login_path}",
                json=payload_body,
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
        device_label = f"{socket.gethostname()} ({ctx_name})"
        os_name = f"{platform.system()} {platform.release()}".strip()
        try:
            verified_user, jwt_token = _authenticate_with_password(
                normalized_base,
                login_user,
                password,
                device_label=device_label,
                os_name=os_name,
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
    permissions: Annotated[
        bool,
        typer.Option(
            "--permissions",
            "-p",
            help="Display effective roles and granted dot-notation permissions",
        ),
    ] = False,
    role: Annotated[
        str | None,
        typer.Option(
            "--role",
            "-r",
            help="Preview effective permissions when viewing as a specific role",
        ),
    ] = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit machine-readable JSON output"),
    ] = False,
) -> None:
    """Show the active (or specified) cluster context, roles, and granted permissions."""
    store = get_default_context_store()
    cfg = store.load()
    target_name = cluster.strip() if cluster else cfg.active_context
    if not target_name:
        authz = AuthzContext.from_roles("default", ["user"], active_role=role)
        if as_json:
            console.print(
                json.dumps(
                    {
                        "context": "local",
                        "user": "default",
                        "auth": "none",
                        "roles": sorted(authz.roles),
                        "role_mask": authz.role_mask,
                        "permissions": sorted(authz.permissions),
                    },
                    indent=2,
                )
            )
            return
        lines = [
            "context: local (in-process)",
            "user: default",
            "auth: none",
            f"roles: {', '.join(sorted(authz.roles))}",
        ]
        if permissions:
            lines.append(f"permissions ({len(authz.permissions)}):")
            lines.extend(f"  - {p}" for p in sorted(authz.permissions))
        console.print("\n".join(lines))
        return

    ctx = cfg.contexts.get(target_name)
    if ctx is None:
        console.print(f"[red]Error:[/red] Context '{target_name}' not found.")
        raise typer.Exit(code=1)

    authz_payload = _resolve_remote_whoami(ctx, role=role)
    has_token = "configured" if ctx.token is not None else "none"
    if as_json:
        console.print(
            json.dumps(
                {
                    "context": ctx.name,
                    "controller": ctx.controller_url,
                    "user": ctx.user_id,
                    "token": has_token,
                    **authz_payload,
                },
                indent=2,
            )
        )
        return

    roles_str = ", ".join(authz_payload.get("roles", [])) or "guest"
    perms_list: list[str] = list(authz_payload.get("permissions", []))
    lines = [
        f"context: {ctx.name}",
        f"controller: {ctx.controller_url}",
        f"user: {ctx.user_id}",
        f"token: {has_token}",
        f"roles: {roles_str}",
        f"role_mask: {authz_payload.get('role_mask', 0)}",
    ]
    if role:
        lines.append(f"active_role: {role}")
    if permissions:
        lines.append(f"permissions ({len(perms_list)}):")
        lines.extend(f"  - {p}" for p in perms_list)
    console.print("\n".join(lines))


def _resolve_remote_whoami(
    ctx: ClusterContext, *, role: str | None = None
) -> dict[str, Any]:
    """Query controller /v1/auth/whoami or /dashboard/auth/me, with local fallback."""
    base = ctx.controller_url.rstrip("/")
    headers: dict[str, str] = {"X-Hexaqueue-User": ctx.user_id}
    if role:
        headers["X-Hexaqueue-Active-Role"] = role
    token_val = ctx.token.get_secret_value() if ctx.token is not None else None
    if token_val:
        if "." in token_val and token_val.startswith("hxq_"):
            headers["X-Hexaqueue-Token"] = token_val
        else:
            headers["Authorization"] = f"Bearer {token_val}"

    try:
        with httpx.Client(timeout=5.0) as client:
            if not hasattr(client, "get"):
                raise httpx.HTTPError("Mock client does not support GET")
            if token_val and not token_val.startswith("hxq_"):
                me_resp = client.get(f"{base}/dashboard/auth/me", headers=headers)
                if me_resp.status_code == 200:
                    data = me_resp.json()
                    raw_roles = (
                        data.get("effective_roles") or data.get("roles") or ["user"]
                    )
                    if role or not data.get("permissions"):
                        scoped = AuthzContext.from_roles(
                            ctx.user_id, raw_roles, active_role=role
                        )
                        return {
                            "roles": sorted(scoped.roles),
                            "role_mask": scoped.role_mask,
                            "permissions": sorted(scoped.permissions),
                        }
                    return {
                        "roles": raw_roles,
                        "role_mask": data.get("role_mask", 0),
                        "permissions": data.get("permissions", []),
                    }
                if me_resp.status_code == 401:
                    console.print(
                        "[yellow]Warning:[/yellow] Stored session token expired or rejected; run `hq auth login`."
                    )
            resp = client.get(f"{base}/v1/auth/whoami", headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "roles": data.get("roles", []),
                    "role_mask": data.get("role_mask", 0),
                    "permissions": data.get("permissions", []),
                }
    except httpx.HTTPError as exc:
        # Offline / unreachable controller: fall back to local normalized user permissions.
        get_logger(__name__).debug(
            f"Remote whoami lookup failed ({exc}); using local fallback."
        )

    fallback = AuthzContext.from_roles(ctx.user_id, ["user"], active_role=role)
    return {
        "roles": sorted(fallback.roles),
        "role_mask": fallback.role_mask,
        "permissions": sorted(fallback.permissions),
    }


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
