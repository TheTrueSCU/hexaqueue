"""Active compute nodes table and diagrams-generated cluster topology SVG view."""

from __future__ import annotations

from diagrams import Diagram
from nicegui import ui

from hexaqueue_dashboard.adapters.ui.nodes_view.board import (
    _format_infra_logs_plain_text,
    open_node_inspection_drawer,
    render_nodes_section,
)
from hexaqueue_dashboard.adapters.ui.nodes_view.notifications import (
    render_burst_pool_status_bar,
    scaling_render_key,
)
from hexaqueue_dashboard.adapters.ui.nodes_view.rows import (
    BURST_POOL_COLUMNS,
    NODE_TABLE_COLUMNS,
    _is_baseline_worker,
    build_burst_pool_rows,
    build_node_rows,
)
from hexaqueue_dashboard.adapters.ui.nodes_view.topology import (
    _TOPOLOGY_SVG_CACHE,
    _inline_svg_images,
    build_node_metrics_histogram_svg,
    generate_cluster_topology_svg,
    record_node_metrics_samples,
)

__all__ = [
    "_format_infra_logs_plain_text",
    "_inline_svg_images",
    "_is_baseline_worker",
    "_TOPOLOGY_SVG_CACHE",
    "build_burst_pool_rows",
    "build_node_metrics_histogram_svg",
    "build_node_rows",
    "BURST_POOL_COLUMNS",
    "Diagram",
    "generate_cluster_topology_svg",
    "NODE_TABLE_COLUMNS",
    "open_node_inspection_drawer",
    "record_node_metrics_samples",
    "render_burst_pool_status_bar",
    "render_nodes_section",
    "scaling_render_key",
    "ui",
]
