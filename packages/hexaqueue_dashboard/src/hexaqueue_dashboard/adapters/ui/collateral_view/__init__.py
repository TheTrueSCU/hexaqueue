"""Collateral & Quarantine management board for the Hexaqueue Operator Console."""

from __future__ import annotations

from nicegui import ui

from hexaqueue_dashboard.adapters.ui.collateral_view.board import (
    render_collateral_section,
)
from hexaqueue_dashboard.adapters.ui.collateral_view.dialogs import (
    _open_delete_dialog,
    _open_gc_config_dialog,
    _open_purge_selected_dialog,
    _open_purge_unused_dialog,
    _parse_optional_pos_int_input,
    open_collateral_inspection_drawer,
)
from hexaqueue_dashboard.adapters.ui.collateral_view.rows import (
    COLLATERAL_TABLE_COLUMNS,
    _format_bytes_human,
    build_collateral_rows,
    compute_auto_removal_display,
    compute_remaining_ttl_display,
    filter_purgeable_selected_rows,
    find_worker_cache_nodes,
)

__all__ = [
    "_format_bytes_human",
    "_open_delete_dialog",
    "_open_gc_config_dialog",
    "_open_purge_selected_dialog",
    "_open_purge_unused_dialog",
    "_parse_optional_pos_int_input",
    "build_collateral_rows",
    "COLLATERAL_TABLE_COLUMNS",
    "compute_auto_removal_display",
    "compute_remaining_ttl_display",
    "filter_purgeable_selected_rows",
    "find_worker_cache_nodes",
    "open_collateral_inspection_drawer",
    "render_collateral_section",
    "ui",
]
