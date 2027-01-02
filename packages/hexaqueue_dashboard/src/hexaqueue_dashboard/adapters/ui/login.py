"""NiceGUI authentication, session resolution, and login card view.

Notes/Architectural Intent:
    Handles JWT verification from NiceGUI per-user storage and renders the
    WCAG 2.1 AA sign-in card with Enter-key submission and tunnel liveness badge.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from hexastack_auth.domain.models import Identity
from nicegui import app as nicegui_app
from nicegui import ui
from pydantic import SecretStr

from hexaqueue_core.domain.rbac import AuthzContext, Permission
from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
from hexaqueue_dashboard.adapters.auth import DashboardAuthManager
from hexaqueue_dashboard.adapters.auth.audit import record_rbac_audit
from hexaqueue_dashboard.adapters.github_device_flow import GitHubDeviceFlowClient
from hexaqueue_dashboard.adapters.ui.status import render_live_status_widget
from hexaqueue_dashboard.adapters.ui.workstations_view import (
    render_my_workstations_section,
)
from hexaqueue_server.domain.rbac import ExternalIdentityLink


def resolve_session_identity(auth_manager: DashboardAuthManager) -> Identity | None:
    """Resolve authenticated Identity from NiceGUI per-user session storage.

    Args:
        auth_manager: DashboardAuthManager used to verify stored JWT.

    Returns:
        Verified Identity if present and valid, otherwise None.
    """
    token = nicegui_app.storage.user.get("jwt")
    if not token:
        return None
    try:
        return auth_manager.verify_token(str(token))
    except Exception:
        nicegui_app.storage.user.pop("jwt", None)
        return None


def render_login_panel(
    auth_manager: DashboardAuthManager,
    *,
    live_status_js_url: str | None = None,
) -> None:
    """Render the NiceGUI login card for `rjdw` / `hexaqueue-ci` web credentials.

    Args:
        auth_manager: DashboardAuthManager validating credentials.
        live_status_js_url: Optional URL for the static `live_status.js` script.
    """
    with ui.card().classes("w-full max-w-md mx-auto mt-12 p-6"):
        with ui.row().classes("w-full items-center justify-between mb-2"):
            ui.label("Hexaqueue Operator Sign In").classes("text-xl font-bold")
            render_live_status_widget(live_status_js_url, mode="tunnel")
        username = ui.input("Username", placeholder="rjdw").classes("w-full")
        password = ui.input(
            "Web Password / CI Token", password=True, password_toggle_button=True
        ).classes("w-full")
        error_label = ui.label("").classes("text-red-500 text-sm")

        def _handle_login() -> None:
            try:
                identity = auth_manager.authenticate_user(
                    username.value or "", password.value or ""
                )
                nicegui_app.storage.user["jwt"] = auth_manager.issue_token(identity)
                ui.navigate.reload()
            except Exception:
                error_label.text = "Invalid username or credential."

        ui.button("Sign In", on_click=_handle_login, icon="login").props(
            'aria-label="Sign in to Hexaqueue Dashboard"'
        ).tooltip("Authenticate with Hexaqueue web credentials")
        username.on("keydown.enter", _handle_login)
        password.on("keydown.enter", _handle_login)


def open_change_password_dialog(
    auth_manager: DashboardAuthManager,
    identity: Identity,
) -> None:
    """Open an accessible Change Password modal backed by `rotate_password()`.

    Args:
        auth_manager: DashboardAuthManager handling credential verification & hashing.
        identity: Verified caller Identity whose credential is being rotated.

    Notes/Architectural Intent:
        Mirrors `hq auth rotate-password` in the web console without coupling
        to `hexaqueue_cli`, enforcing password confirmation and current
        credential verification.
    """
    with (
        ui.dialog() as dialog,
        ui.card().classes("w-full sm:w-96 max-w-[100vw] p-4 sm:p-6 gap-3"),
    ):
        ui.label("Change Password").classes("text-lg font-bold")
        current_input = (
            ui.input(
                "Current Password",
                password=True,
                password_toggle_button=True,
            )
            .props('aria-label="Current Password"')
            .classes("w-full")
        )
        new_input = (
            ui.input(
                "New Password",
                password=True,
                password_toggle_button=True,
            )
            .props('aria-label="New Password"')
            .classes("w-full")
        )
        confirm_input = (
            ui.input(
                "Confirm New Password",
                password=True,
                password_toggle_button=True,
            )
            .props('aria-label="Confirm New Password"')
            .classes("w-full")
        )
        status_label = ui.label("").classes("text-xs text-red-400")

        def _submit_rotation() -> None:
            cur_val = str(current_input.value or "")
            new_val = str(new_input.value or "")
            conf_val = str(confirm_input.value or "")
            if not cur_val or not new_val:
                status_label.text = "Current and new passwords are required."
                return
            if new_val != conf_val:
                status_label.text = "New passwords do not match."
                return
            if len(new_val) < 8:
                status_label.text = "New password must be at least 8 characters."
                return
            try:
                auth_manager.rotate_password(
                    identity.user_id,
                    SecretStr(cur_val),
                    SecretStr(new_val),
                )
            except HTTPException as exc:
                status_label.text = str(exc.detail)
                return
            ui.notify("Password updated.", type="positive")
            dialog.close()

        confirm_input.on("keydown.enter", _submit_rotation)
        with ui.row().classes("w-full justify-end gap-2 mt-2"):
            ui.button("Cancel", on_click=dialog.close).props(
                'color="grey-8" aria-label="Cancel password change"'
            )
            ui.button("Update Password", on_click=_submit_rotation).props(
                'color="primary" aria-label="Confirm password change"'
            )

    dialog.open()


def _render_workstation_sessions_section(
    dialog: Any,
    auth_manager: DashboardAuthManager,
    identity: Identity,
    authz_ctx: AuthzContext,
) -> None:
    """Render authenticated CLI/workstation sessions with Suspend/Resume/Revoke controls."""
    is_admin = authz_ctx.has_permission(Permission.RBAC_PRINCIPALS_MANAGE)
    ui.label(
        "All Authenticated Workstations" if is_admin else "Authenticated Workstations"
    ).classes("text-sm font-semibold")
    sessions = auth_manager.rbac_store.list_cli_sessions(
        None if is_admin else identity.user_id
    )
    owner_scope = None if is_admin else identity.user_id
    if not sessions:
        ui.label("No active CLI/workstation sessions").classes("text-xs text-grey-4")
        return

    for sess in sessions:

        def _toggle_suspend(
            sid: str = sess.session_id,
            label: str = sess.device_label,
            current_status: str = sess.status,
        ) -> None:
            if current_status == "suspended":
                auth_manager.rbac_store.resume_cli_session(sid, owner_scope)
                ui.notify(f"Resumed session '{label}'.", type="positive")
            else:
                auth_manager.rbac_store.suspend_cli_session(sid, owner_scope)
                ui.notify(f"Suspended session '{label}'.", type="warning")
            dialog.close()

        def _revoke_one(
            sid: str = sess.session_id, label: str = sess.device_label
        ) -> None:
            auth_manager.rbac_store.revoke_cli_session(
                sid, owner_scope, datetime.now(UTC).isoformat()
            )
            ui.notify(f"Revoked session '{label}'.", type="info")
            dialog.close()

        with ui.row().classes("w-full items-center justify-between gap-2 text-xs"):
            ui.label(
                f"{sess.principal_id}@{sess.device_label} "
                f"[{sess.os_name} | {sess.client_ip} | {sess.status}]"
            ).classes("text-grey-3 truncate")
            with ui.row().classes("gap-1"):
                pause_label = "Resume" if sess.status == "suspended" else "Suspend"
                ui.button(pause_label, on_click=_toggle_suspend).props(
                    f'dense flat color="amber" aria-label="{pause_label} session {sess.device_label}"'
                )
                ui.button("Revoke", on_click=_revoke_one).props(
                    f'dense flat color="negative" aria-label="Revoke session {sess.device_label}"'
                )

    def _revoke_all() -> None:
        count = auth_manager.rbac_store.revoke_all_cli_sessions(
            identity.user_id, datetime.now(UTC).isoformat()
        )
        ui.notify(f"Revoked {count} workstation session(s).", type="info")
        dialog.close()

    ui.button("Revoke My Sessions", on_click=_revoke_all, icon="link_off").props(
        'dense color="negative" aria-label="Revoke all my sessions"'
    )


def _build_profile_authz_context(identity: Identity) -> AuthzContext:
    """Compile ``AuthzContext`` for the Profile modal including team scopes."""
    claims = getattr(identity, "claims", None) or {}
    raw_teams = claims.get("teams") if isinstance(claims, dict) else ()
    raw_lead_teams = claims.get("lead_teams") if isinstance(claims, dict) else ()
    return AuthzContext.from_roles(
        identity.user_id,
        identity.roles,
        explicit_permissions=identity.permissions,
        project_ids=[str(t) for t in (raw_teams or ()) if str(t).strip()],
        lead_team_ids=[str(t) for t in (raw_lead_teams or ()) if str(t).strip()],
    )


def _render_profile_teams(authz_ctx: AuthzContext) -> None:
    """Render 'Your Teams' badges inside the Operator Profile modal."""
    if not authz_ctx.project_ids:
        return
    ui.label("Your Teams").classes("text-sm font-semibold")
    with ui.row().classes("w-full flex-wrap gap-1"):
        for tid in sorted(authz_ctx.project_ids):
            role_label = "lead" if tid in authz_ctx.lead_team_ids else "member"
            ui.label(f"{tid} ({role_label})").classes(
                "text-xs px-2 py-0.5 rounded bg-slate-700 text-slate-100"
            )


def open_profile_dialog(
    auth_manager: DashboardAuthManager,
    identity: Identity,
    *,
    github_client: GitHubDeviceFlowClient | None = None,
    nodes: Sequence[NodeTelemetryPulse] = (),
) -> None:
    """Open an accessible Operator Profile modal housing account controls.

    Args:
        auth_manager: DashboardAuthManager managing RBAC links and passwords.
        identity: Verified caller Identity for the current session.
        github_client: Optional GitHubDeviceFlowClient override for testing.
        nodes: Current cluster node telemetry pulses for role-scoped workstation visibility.

    Notes/Architectural Intent:
        Consolidates GitHub identity linking (Device Flow), Change Password,
        and Sign Out into a single modal so the desktop and mobile top bars
        remain uncluttered. Raw GitHub access tokens are never persisted.
    """
    gh_client = github_client or GitHubDeviceFlowClient()
    authz_ctx = _build_profile_authz_context(identity)
    roles_text = ", ".join(sorted(authz_ctx.roles)) or "guest"
    pending_device_code: dict[str, str] = {"code": ""}

    with (
        ui.dialog() as dialog,
        ui.card().classes("w-full sm:w-[26rem] max-w-[100vw] p-4 sm:p-6 gap-3"),
    ):
        ui.label("Operator Profile").classes("text-lg font-bold")
        ui.label(f"{identity.user_id} ({roles_text})").classes("text-sm text-grey-4")
        _render_profile_teams(authz_ctx)

        if hasattr(ui, "expansion") and hasattr(ui, "scroll_area"):
            with (
                ui.expansion(
                    f"Effective Permissions ({len(authz_ctx.permissions)})",
                    icon="verified_user",
                ).classes("w-full"),
                ui.scroll_area().classes("max-h-40 w-full"),
            ):
                for perm in sorted(authz_ctx.permissions):
                    ui.label(perm).classes("text-xs font-mono text-grey-3")

        ui.separator()
        ui.label("GitHub Identity").classes("text-sm font-semibold")

        links = auth_manager.rbac_store.get_external_identities(identity.user_id)
        github_link = next((lk for lk in links if lk.provider == "github"), None)
        status_label = ui.label("").classes("text-xs text-grey-4")

        def _unlink_github() -> None:
            removed = auth_manager.rbac_store.unlink_external_identity(
                identity.user_id, "github"
            )
            if removed:
                record_rbac_audit(
                    auth_manager,
                    actor_id=identity.user_id,
                    action="external_identity.unlink",
                    resource_type="external_identity",
                    resource_id=f"github:{identity.user_id}",
                    reason="Unlinked GitHub identity from profile dialog",
                    metadata={"provider": "github"},
                )
            ui.notify("GitHub account unlinked.", type="info")
            dialog.close()

        def _start_github_link() -> None:
            if not gh_client.is_configured:
                status_label.text = (
                    "Set HEXAQUEUE_GITHUB_OAUTH_CLIENT_ID to enable GitHub linking."
                )
                return
            try:
                started = gh_client.start()
            except RuntimeError as exc:
                status_label.text = str(exc)
                return
            pending_device_code["code"] = started.device_code
            status_label.text = (
                f"Enter code {started.user_code} at {started.verification_uri} "
                "then click Verify & Link."
            )

        def _poll_github_link() -> None:
            code = pending_device_code["code"]
            if not code:
                status_label.text = "Start GitHub linking first."
                return
            result = gh_client.poll_and_fetch_user(code)
            if result.status != "linked" or result.user is None:
                status_label.text = (
                    result.error_description or f"Status: {result.status}"
                )
                return
            try:
                auth_manager.rbac_store.link_external_identity(
                    ExternalIdentityLink(
                        principal_id=identity.user_id,
                        provider=gh_client.provider_name,
                        external_id=result.user.external_id,
                        external_login=result.user.external_login,
                        linked_at=datetime.now(UTC).isoformat(),
                    )
                )
            except ValueError as exc:
                status_label.text = str(exc)
                return
            record_rbac_audit(
                auth_manager,
                actor_id=identity.user_id,
                action="external_identity.link",
                resource_type="external_identity",
                resource_id=f"{gh_client.provider_name}:{result.user.external_id}",
                reason=f"Linked {gh_client.provider_name} account '@{result.user.external_login}'",
                metadata={
                    "provider": gh_client.provider_name,
                    "external_id": result.user.external_id,
                    "external_login": result.user.external_login,
                },
            )
            ui.notify(f"Linked GitHub @{result.user.external_login}.", type="positive")
            dialog.close()

        if github_link is not None:
            ui.label(
                f"Linked: @{github_link.external_login} (ID: {github_link.external_id})"
            ).classes("text-sm text-green-400")
            ui.button("Unlink GitHub", on_click=_unlink_github, icon="link_off").props(
                'color="grey-8" aria-label="Unlink GitHub account"'
            )
        else:
            ui.label("Not linked").classes("text-sm text-grey-4")
            with ui.row().classes("w-full gap-2 flex-wrap"):
                ui.button(
                    "Link GitHub", on_click=_start_github_link, icon="link"
                ).props('color="grey-8" aria-label="Start GitHub Device Flow linking"')
                ui.button(
                    "Verify & Link", on_click=_poll_github_link, icon="verified_user"
                ).props(
                    'color="primary" aria-label="Verify GitHub device authorization"'
                )

        ui.separator()
        _render_workstation_sessions_section(dialog, auth_manager, identity, authz_ctx)
        ui.separator()
        render_my_workstations_section(nodes, authz_ctx)
        ui.separator()

        def _open_password() -> None:
            dialog.close()
            open_change_password_dialog(auth_manager, identity)

        def _sign_out() -> None:
            nicegui_app.storage.user.pop("jwt", None)
            ui.navigate.reload()

        with ui.row().classes("w-full justify-between items-center gap-2 flex-wrap"):
            ui.button("Change Password", on_click=_open_password, icon="key").props(
                'color="grey-8" aria-label="Change password"'
            )
            ui.button("Sign Out", on_click=_sign_out, icon="logout").props(
                'color="negative" aria-label="Sign out"'
            )
        with ui.row().classes("w-full justify-end mt-1"):
            ui.button("Close", on_click=dialog.close).props(
                'flat color="grey-4" aria-label="Close operator profile"'
            )

    dialog.open()


__all__ = [
    "open_change_password_dialog",
    "open_profile_dialog",
    "render_login_panel",
    "resolve_session_identity",
]
