"""Main NiceGUI console panel and FastAPI dashboard mount entrypoint."""

from __future__ import annotations

import asyncio
import os
import secrets

from fastapi import FastAPI
from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import (
    mount_pwa_assets,
    mount_static_assets,
    register_responsive_layout,
    render_pwa_head_tags,
    ui_page,
)
from nicegui import app as nicegui_app
from nicegui import ui

from hexaqueue_core.domain.cqrs import (
    ClusterStatsReport,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_dashboard.adapters.auth import DashboardAuthManager
from hexaqueue_dashboard.adapters.nicegui_ui.sections import (
    _apply_role_switch,
    _render_cluster_body_content,
    _render_console_header,
    _render_filter_bar,
    _render_kpi_and_tabs,
    _sync_filter_controls,
)
from hexaqueue_dashboard.adapters.nicegui_ui.snapshot import (
    _apply_body_refresh,
    _fetch_cluster_snapshot,
    _resolve_is_admin_view,
    _resolve_static_dir,
    _selective_refresh_needed,
)
from hexaqueue_dashboard.adapters.ui.inspection_drawer import refresh_active_drawer
from hexaqueue_dashboard.adapters.ui.login import (
    render_login_panel,
    resolve_session_identity,
)
from hexaqueue_dashboard.adapters.ui.logs_view import render_live_logs_page
from hexaqueue_dashboard.adapters.ui.state import ConsoleUIState, DrawerUIState
from hexaqueue_server.domain.models import RunStatusReport
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse


async def _render_console_panel(
    pipeline: ExecutionPipeline,
    identity: Identity,
    *,
    auth_manager: DashboardAuthManager | None = None,
    live_status_js_url: str | None = None,
) -> None:
    """Render the authenticated Hexaqueue operator console.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        auth_manager: Optional DashboardAuthManager for password rotation.
        live_status_js_url: Optional URL for the static `live_status.js` script.
    """
    roles_label = ", ".join(sorted(identity.roles))
    default_role = "admin" if "admin" in identity.roles else "user"
    drawer_host = ui.column().classes("w-0 h-0")
    ui_state = ConsoleUIState(
        active_role=default_role,
        drawer=DrawerUIState(host=drawer_host),
    )
    snapshot_box: list[
        tuple[
            ClusterStatsReport,
            list[NodeTelemetryPulse],
            list[JobSpec],
            list[RunStatusReport],
            str,
        ]
    ] = [
        await _fetch_cluster_snapshot(
            pipeline,
            identity,
            elevate_admin=_resolve_is_admin_view(identity, ui_state.active_role),
            ui_state=ui_state,
            rbac_store=getattr(auth_manager, "rbac_store", None),
        )
    ]

    def _notify_live_badge(changed: bool) -> None:
        flag = "true" if changed else "false"
        ui.run_javascript(
            "window.dispatchEvent(new CustomEvent('hq:cluster-update', "
            f"{{detail: {{changed: {flag}}}}}))"
        )

    refresh_lock = asyncio.Lock()
    _bg_tasks: set[asyncio.Task[None]] = set()

    def _refresh_views() -> None:
        _kpi_and_tabs.refresh()
        _cluster_body.refresh()

    async def _refresh_now(*, force: bool = False) -> None:
        async with refresh_lock:
            _, _, _, _, prev_fp = snapshot_box[0]
            next_data = await _fetch_cluster_snapshot(
                pipeline,
                identity,
                elevate_admin=_resolve_is_admin_view(identity, ui_state.active_role),
                ui_state=ui_state,
                rbac_store=getattr(auth_manager, "rbac_store", None),
            )
            any_changed, refresh_kpi, refresh_body = _selective_refresh_needed(
                ui_state.tab, prev_fp, next_data[4], force=force
            )
            if any_changed:
                snapshot_box[0] = next_data
                if refresh_kpi:
                    _kpi_and_tabs.refresh()
                if refresh_body:
                    _apply_body_refresh(ui_state, next_data, _cluster_body, force=force)
                await refresh_active_drawer(
                    pipeline,
                    identity,
                    ui_state.drawer,
                    next_data[2],
                    next_data[3],
                    on_mutated=_handle_manual_refresh,
                    on_filter_run=_filter_to_run,
                )
            _notify_live_badge(any_changed)

    async def _handle_manual_refresh() -> None:
        await _refresh_now(force=True)

    async def _handle_timer_tick() -> None:
        if refresh_lock.locked():
            return
        await _refresh_now(force=False)

    def _sync_filter_visibility() -> None:
        _sync_filter_controls(ui_state)

    def _filter_to_run(run_id: str) -> None:
        ui_state.tab = "jobs"
        _sync_filter_visibility()
        ui_state.filters.search = run_id
        search_input = ui_state.filters.controls.get("search_input")
        if search_input is not None:
            search_input.value = run_id
        _refresh_views()

    def _switch_view(tab: str, *, status_filter: str | None = None) -> None:
        ui_state.tab = tab
        _sync_filter_visibility()
        if status_filter is not None:
            ui_state.filters.status = status_filter
            status_select = ui_state.filters.controls.get("status_select")
            if status_select is not None:
                status_select.value = status_filter
        _refresh_views()
        task = asyncio.create_task(_refresh_now())
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)

    def _clear_filters() -> None:
        _reset_filter_controls(ui_state)
        _refresh_views()

    @ui.refreshable
    def _kpi_and_tabs() -> None:
        _render_kpi_and_tabs(
            snapshot_box[0],
            ui_state,
            _switch_view,
            identity=identity,
            is_admin_view=_resolve_is_admin_view(identity, ui_state.active_role),
        )

    @ui.refreshable
    async def _cluster_body() -> None:
        await _render_cluster_body_content(
            pipeline,
            identity,
            snapshot_box[0],
            ui_state,
            auth_manager=auth_manager,
            on_mutated=_handle_manual_refresh,
            on_filter_run=_filter_to_run,
            on_refresh=_refresh_views,
        )

    async def _on_role_change(new_role: str) -> None:
        _apply_role_switch(identity, ui_state, new_role)
        await _refresh_now(force=True)

    def _on_csp_toggle(enabled: bool) -> None:
        ui_state.show_csp_details = enabled
        _refresh_views()

    _render_console_header(
        identity,
        roles_label,
        live_status_js_url,
        auth_manager,
        _handle_manual_refresh,
        active_role=ui_state.active_role,
        on_role_change=_on_role_change,
        show_csp_details=ui_state.show_csp_details,
        on_csp_toggle=_on_csp_toggle,
        nodes_getter=lambda: snapshot_box[0][1],
    )

    _kpi_and_tabs()

    _render_filter_bar(ui_state, _refresh_views, _clear_filters)

    await _cluster_body()
    ui.timer(2.0, _handle_timer_tick)


def _reset_filter_controls(ui_state: ConsoleUIState) -> None:
    """Reset shared filter state and corresponding NiceGUI input widgets."""
    ui_state.filters.search = ""
    ui_state.filters.status = "ALL"
    ui_state.filters.owner = "ALL"
    for key, default in (
        ("search_input", ""),
        ("status_select", "ALL"),
        ("owner_select", "ALL"),
    ):
        ctrl = ui_state.filters.controls.get(key)
        if ctrl is not None:
            ctrl.value = default


def mount_dashboard_ui(
    app: FastAPI,
    pipeline: ExecutionPipeline,
    *,
    auth_manager: DashboardAuthManager | None = None,
    mount_path: str = "/dashboard/ui",
) -> None:
    """Mount the NiceGUI operator console onto a FastAPI application.

    Args:
        app: Target FastAPI application instance.
        pipeline: Shared CQRS ExecutionPipeline.
        auth_manager: Optional DashboardAuthManager instance.
        mount_path: URL path for the NiceGUI dashboard page.

    Notes/Architectural Intent:
        Uses `hexastack_ui.adapters.nicegui.mount_ui_app` and `ui_page` so all
        dashboard actions flow through the shared CQRS pipeline and `hexastack-auth`
        RBAC checks.
    """
    manager = (
        auth_manager
        or getattr(app.state, "auth_manager", None)
        or DashboardAuthManager()
    )
    app.state.auth_manager = manager

    static_dir = _resolve_static_dir()
    live_status_js_path = static_dir / "live_status.js" if static_dir else None
    live_status_js_url = (
        nicegui_app.add_static_file(local_file=live_status_js_path)
        if live_status_js_path is not None and live_status_js_path.is_file()
        else None
    )
    timeline_js_path = static_dir / "history_timeline.js" if static_dir else None
    timeline_js_url = (
        nicegui_app.add_static_file(local_file=timeline_js_path)
        if timeline_js_path is not None and timeline_js_path.is_file()
        else None
    )
    mount_static_assets("/_hexastack/ui/static")
    favicon_candidate = static_dir / "hexaqueue_dark.png" if static_dir else None
    favicon_url = (
        nicegui_app.add_static_file(local_file=favicon_candidate)
        if favicon_candidate is not None and favicon_candidate.is_file()
        else None
    )

    pwa_enabled = os.environ.get("HEXAQUEUE_PWA_ENABLED", "1").strip().lower() not in (
        "0",
        "false",
        "no",
    )
    mount_dir = mount_path.rstrip("/").rsplit("/", 1)[0] or ""
    pwa_scope = f"{mount_dir}/"
    pwa_manifest_path = f"{pwa_scope}manifest.webmanifest"
    pwa_sw_path = f"{pwa_scope}sw.js"
    pwa_offline_path = f"{pwa_scope}offline.html"
    pwa_name = os.environ.get("HEXAQUEUE_PWA_NAME", "Hexaqueue Operator Console")
    pwa_short_name = os.environ.get("HEXAQUEUE_PWA_SHORT_NAME", "Hexaqueue")
    pwa_theme_color = os.environ.get("HEXAQUEUE_PWA_THEME_COLOR", "#0f172a")
    pwa_background_color = os.environ.get("HEXAQUEUE_PWA_BACKGROUND_COLOR", "#1d4ed8")
    pwa_offline_title = os.environ.get(
        "HEXAQUEUE_PWA_OFFLINE_TITLE", "Hexaqueue Console Unreachable"
    )
    pwa_offline_message = os.environ.get(
        "HEXAQUEUE_PWA_OFFLINE_MESSAGE",
        "Unable to reach the Hexaqueue controller. Check your network or Tailscale connection and try again.",
    )
    pwa_offline_retry_label = os.environ.get(
        "HEXAQUEUE_PWA_OFFLINE_RETRY_LABEL", "Retry Connection"
    )
    pwa_offline_bg_color = os.environ.get("HEXAQUEUE_PWA_OFFLINE_BG_COLOR", "#020617")
    if pwa_enabled:
        mount_pwa_assets(
            app,
            name=pwa_name,
            short_name=pwa_short_name,
            start_url=mount_path,
            scope=pwa_scope,
            theme_color=pwa_theme_color,
            background_color=pwa_background_color,
            icon_url=favicon_url,
            manifest_path=pwa_manifest_path,
            sw_path=pwa_sw_path,
            offline_path=pwa_offline_path,
            offline_title=pwa_offline_title,
            offline_message=pwa_offline_message,
            offline_retry_label=pwa_offline_retry_label,
            offline_icon_url=favicon_url,
            offline_theme_color=pwa_theme_color,
            offline_background_color=pwa_offline_bg_color,
            offline_accent_color=pwa_background_color,
            offline_auto_retry_seconds=15,
        )

    @ui_page(
        mount_path,
        title="Hexaqueue Operator Console",
        dark=True,
        favicon=favicon_url,
        response_timeout=15.0,
    )
    async def _dashboard_page() -> None:
        ui.colors(primary="#1d4ed8", negative="#b91c1c")
        if timeline_js_url:
            ui.add_head_html(f'<script src="{timeline_js_url}"></script>')
        register_responsive_layout(static_prefix="/_hexastack/ui/static")
        if pwa_enabled:
            render_pwa_head_tags(
                manifest_path=pwa_manifest_path,
                sw_path=pwa_sw_path,
                scope=pwa_scope,
                theme_color=pwa_theme_color,
                apple_touch_icon=favicon_url,
                apple_mobile_web_app_title=pwa_short_name,
            )
        identity = resolve_session_identity(manager)
        if identity is None:
            render_login_panel(manager, live_status_js_url=live_status_js_url)
            return
        await _render_console_panel(
            pipeline,
            identity,
            auth_manager=manager,
            live_status_js_url=live_status_js_url,
        )

    logs_mount_path = f"{mount_path.rstrip('/')}/logs/{{job_id}}"

    @ui_page(
        logs_mount_path,
        title="Hexaqueue Live Logs",
        dark=True,
        favicon=favicon_url,
        response_timeout=15.0,
    )
    async def _job_logs_page(job_id: str) -> None:
        ui.colors(primary="#1d4ed8", negative="#b91c1c")
        identity = resolve_session_identity(manager)
        if identity is None:
            render_login_panel(manager, live_status_js_url=live_status_js_url)
            return
        await render_live_logs_page(
            pipeline,
            identity,
            job_id,
            back_url=mount_path,
        )

    storage_secret = os.environ.get("HEXAQUEUE_JWT_SECRET") or secrets.token_urlsafe(32)
    ui.run_with(
        app,
        title="Hexaqueue Operator Console",
        dark=True,
        language="en-US",
        storage_secret=storage_secret,
    )


__all__ = [
    "_render_console_panel",
    "mount_dashboard_ui",
]
