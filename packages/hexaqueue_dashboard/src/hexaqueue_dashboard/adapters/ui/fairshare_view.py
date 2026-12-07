"""Fair-Share hierarchy and elastic OCI worker pool quota view.

Notes/Architectural Intent:
    Queries `GetFairShareTreeQuery` through `ExecutionPipeline` and pairs it
    with elastic worker pool capacity telemetry across all configured burst
    pools using WCAG 2.1 AA high-contrast cards, tables, and `ui.tree`.
"""

from __future__ import annotations

import os

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import dispatch_query
from nicegui import ui

from hexaqueue_core.domain.cqrs import ClusterStatsReport, GetFairShareTreeQuery
from hexaqueue_core.domain.explainability import (
    FairShareNodeReport,
    FairShareTreeReport,
)
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_dashboard.adapters.ui.components import render_kv_strip
from hexaqueue_dashboard.adapters.ui.nodes_view import (
    _is_baseline_worker,
    build_burst_pool_rows,
)
from hexaqueue_dashboard.adapters.ui.tables import (
    build_mobile_card_slot,
    create_responsive_table,
)
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse

FAIRSHARE_COLUMNS: list[dict[str, object]] = [
    {"name": "id", "label": "Account / User", "field": "id", "align": "left"},
    {"name": "parent_id", "label": "Parent", "field": "parent_id", "align": "left"},
    {"name": "shares", "label": "Shares", "field": "shares", "align": "right"},
    {
        "name": "target_share",
        "label": "Target %",
        "field": "target_share",
        "align": "right",
    },
    {
        "name": "decayed_usage",
        "label": "Decayed Usage",
        "field": "decayed_usage",
        "align": "right",
    },
    {
        "name": "fairshare_factor",
        "label": "Fair-Share F",
        "field": "fairshare_factor",
        "align": "right",
    },
]


def _flatten_fairshare_rows(node: FairShareNodeReport) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = [
        {
            "id": node.id,
            "parent_id": node.parent_id or "—",
            "shares": f"{node.shares:.1f}",
            "target_share": f"{node.target_share * 100:.1f}%",
            "decayed_usage": f"{node.decayed_usage:.2f}",
            "fairshare_factor": f"{node.fairshare_factor:.3f}",
        }
    ]
    for child in node.children:
        rows.extend(_flatten_fairshare_rows(child))
    return rows


def build_fairshare_tree_nodes(
    node: FairShareNodeReport,
) -> list[dict[str, object]]:
    """Convert FairShareNodeReport hierarchy into NiceGUI `ui.tree` nodes.

    Args:
        node: Root FairShareNodeReport node.

    Returns:
        Single-element list containing the hierarchical tree node dict.
    """
    return [
        {
            "id": f"fs:{node.id}",
            "label": (
                f"{node.id} — shares={node.shares:.1f}, "
                f"target={node.target_share * 100:.1f}%, "
                f"F={node.fairshare_factor:.3f}"
            ),
            "children": [
                build_fairshare_tree_nodes(child)[0] for child in node.children
            ],
        }
    ]


def _render_elastic_pool_card(
    pool_nodes: list[NodeTelemetryPulse],
    stats: ClusterStatsReport,
    scaling: ClusterScalingSnapshot | None,
) -> None:
    """Render the elastic burst pool capacity card across all configured pools."""
    pool_rows = build_burst_pool_rows(scaling)
    pool_status = (
        "Active"
        if pool_nodes
        else ("Provisioning" if stats.pending_jobs > 0 else "Idle (Scaled Down)")
    )
    if (
        scaling is not None
        and scaling.scaling_status == "SCALING_UP"
        and not pool_nodes
    ):
        pool_status = "Provisioning"

    env_pool = os.environ.get("HEXAQUEUE_OCI_POOL_NAME", "").strip()
    if len(pool_rows) > 1:
        heading = f"Burst Pools ({len(pool_rows)} configured)"
    elif len(pool_rows) == 1:
        heading = f"Pool: {pool_rows[0]['pool_label']}"
    elif env_pool:
        heading = f"Pool: {env_pool}"
    else:
        heading = "Elastic Burst Pools"

    with ui.card().classes("p-4"):
        ui.label(heading).classes("font-semibold")
        render_kv_strip(
            [("Status", pool_status), ("Pool Workers", len(pool_nodes))],
            label_classes="text-slate-400",
            value_classes="text-slate-200 font-semibold",
            ui_mod=ui,
        )
        for row in pool_rows:
            render_kv_strip(
                [
                    (
                        f"#{row['priority']} {row['pool_label']}",
                        f"{row['ready']}/{row['desired']}",
                    ),
                    ("Circuit", row["circuit_state"]),
                ],
                extra_classes="mt-0.5",
                label_classes="text-slate-400",
                value_classes="text-slate-200",
                ui_mod=ui,
            )


async def render_fairshare_section(
    pipeline: ExecutionPipeline,
    identity: Identity,
    nodes: list[NodeTelemetryPulse],
    stats: ClusterStatsReport,
    *,
    scaling: ClusterScalingSnapshot | None = None,
) -> None:
    """Render Fair-Share hierarchy and elastic OCI worker pool quota panel.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        nodes: Active worker NodeTelemetryPulse records.
        stats: Aggregate ClusterStatsReport metrics.
        scaling: Optional ClusterScalingSnapshot with multi-pool state.
    """
    ui.label("Fair-Share & OCI Pool Quotas").classes("text-lg font-semibold mt-4")

    baseline_nodes = [n for n in nodes if _is_baseline_worker(n.worker_id)]
    pool_nodes = [n for n in nodes if not _is_baseline_worker(n.worker_id)]
    baseline_status = "Active" if baseline_nodes else "Offline"
    with ui.row().classes("w-full flex-wrap gap-4 mt-2"):
        _render_elastic_pool_card(pool_nodes, stats, scaling)
        with ui.card().classes("p-4"):
            ui.label("Baseline Capacity").classes("font-semibold")
            render_kv_strip(
                [
                    ("Status", baseline_status),
                    ("Baseline Workers", len(baseline_nodes)),
                ],
                label_classes="text-slate-400",
                value_classes="text-slate-200 font-semibold",
                ui_mod=ui,
            )
        with ui.card().classes("p-4"):
            ui.label("Queue Demand").classes("font-semibold")
            render_kv_strip(
                [("Running", stats.running_jobs), ("Pending", stats.pending_jobs)],
                label_classes="text-slate-400",
                value_classes="text-slate-200 font-semibold",
                ui_mod=ui,
            )

    is_admin = "admin" in identity.roles
    report: FairShareTreeReport | None = None
    error_msg: str | None = None
    try:
        report = await dispatch_query(
            pipeline,
            GetFairShareTreeQuery(requesting_user=identity.user_id, is_admin=is_admin),
        )
    except Exception as exc:
        error_msg = str(exc)

    if report is None:
        ui.label(f"Fair-share tree unavailable: {error_msg or 'no data'}").classes(
            "text-sm text-slate-300 mt-3"
        )
        return

    render_kv_strip(
        [
            ("Half-Life", f"{report.half_life_seconds:.0f}s"),
            ("Total Decayed Usage", f"{report.total_decayed_usage:.2f}"),
        ],
        extra_classes="mt-3",
        label_classes="text-slate-400",
        value_classes="text-slate-200 font-semibold",
        ui_mod=ui,
    )

    tree_nodes = build_fairshare_tree_nodes(report.root)
    ui.tree(tree_nodes, label_key="label", node_key="id").classes(
        "w-full border rounded p-2 mt-2"
    )
    rows = _flatten_fairshare_rows(report.root)
    fairshare_card_slot = build_mobile_card_slot(
        title_expr="props.row.id",
        subtitle_expr="'Parent: ' + props.row.parent_id",
        exclude_fields=("id", "parent_id"),
    )
    create_responsive_table(
        columns=FAIRSHARE_COLUMNS,
        rows=rows,
        row_key="id",
        secondary_columns=("parent_id", "decayed_usage"),
        classes="w-full mt-3",
        mobile_card_slot=fairshare_card_slot,
        ui_mod=ui,
    )


__all__ = [
    "build_fairshare_tree_nodes",
    "FAIRSHARE_COLUMNS",
    "render_fairshare_section",
]
