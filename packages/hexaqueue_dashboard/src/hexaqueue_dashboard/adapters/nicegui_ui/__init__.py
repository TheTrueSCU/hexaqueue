"""NiceGUI reactive operator console adapter for Hexaqueue Dashboard."""

from __future__ import annotations

from nicegui import app as nicegui_app
from nicegui import ui

from hexaqueue_dashboard.adapters.nicegui_ui.panel import (
    _render_console_panel,
    mount_dashboard_ui,
)
from hexaqueue_dashboard.adapters.nicegui_ui.sections import (
    _apply_role_switch,
    _render_cluster_body_content,
    _render_console_header,
    _render_filter_bar,
    _render_kpi_and_tabs,
    _resolve_authz_for_ui,
    _sync_filter_controls,
)
from hexaqueue_dashboard.adapters.nicegui_ui.snapshot import (
    _apply_body_refresh,
    _fetch_cluster_snapshot,
    _render_kpi_cards,
    _resolve_is_admin_view,
    _resolve_static_dir,
    _selective_refresh_needed,
    _try_update_nodes_table_in_place,
)

__all__ = [
    "_apply_body_refresh",
    "_apply_role_switch",
    "_fetch_cluster_snapshot",
    "_render_cluster_body_content",
    "_render_console_header",
    "_render_console_panel",
    "_render_filter_bar",
    "_render_kpi_and_tabs",
    "_render_kpi_cards",
    "_resolve_authz_for_ui",
    "_resolve_is_admin_view",
    "_resolve_static_dir",
    "_selective_refresh_needed",
    "_sync_filter_controls",
    "_try_update_nodes_table_in_place",
    "mount_dashboard_ui",
    "nicegui_app",
    "ui",
]
