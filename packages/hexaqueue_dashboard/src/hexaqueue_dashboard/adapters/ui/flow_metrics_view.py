"""Flow Metrics tab for job latency, active counts, and worker lifetimes (#213).

Notes/Architectural Intent:
    Reuses the pure domain projection ``build_flow_metrics_report`` from
    ``hexaqueue_core`` and renders WCAG 2.1 AA compliant SVG charts, latency
    percentile cards, terminal outcome strips, and admin-scoped worker lifetime
    tables inside History Explorer.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Sequence

from hexastack_ui.adapters.nicegui import (
    create_responsive_table,
    render_kv_strip,
)
from nicegui import ui

from hexaqueue_core.domain.flow_metrics import (
    FlowMetricsReport,
    FlowMetricsWindow,
    LatencyStats,
    build_flow_metrics_report,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_dashboard.adapters.ui.state import HistoryUIState

_WINDOW_OPTIONS: tuple[tuple[str, str], ...] = (
    ("1h", "1h"),
    ("24h", "24h"),
    ("7d", "7d"),
    ("30d", "30d"),
)

_ACTIVE_SERIES_COLORS: tuple[tuple[str, str, str], ...] = (
    ("running", "Running", "#10b981"),
    ("pending", "Pending", "#38bdf8"),
    ("provisioning", "Provisioning", "#a78bfa"),
    ("blocked", "Blocked", "#f59e0b"),
    ("cleanup", "Cleanup", "#94a3b8"),
)

WORKER_LIFETIME_COLUMNS: list[dict[str, object]] = [
    {"name": "worker_id", "label": "Worker", "field": "worker_id", "align": "left"},
    {
        "name": "jobs_executed",
        "label": "Jobs",
        "field": "jobs_executed",
        "align": "right",
    },
    {"name": "lifetime", "label": "Lifetime", "field": "lifetime", "align": "right"},
    {"name": "busy", "label": "Busy", "field": "busy", "align": "right"},
    {"name": "idle", "label": "Idle", "field": "idle", "align": "right"},
    {"name": "idle_pct", "label": "Idle %", "field": "idle_pct", "align": "right"},
]


def _format_duration(seconds: float) -> str:
    """Format a duration in seconds as a compact human-readable label."""
    if seconds < 60.0:
        return f"{seconds:.1f}s"
    if seconds < 3600.0:
        return f"{seconds / 60.0:.1f}m"
    return f"{seconds / 3600.0:.1f}h"


def _resolve_window(raw_window: str) -> FlowMetricsWindow:
    """Map a UI window string to ``FlowMetricsWindow`` with safe fallback."""
    for member in FlowMetricsWindow:
        if member.value == raw_window:
            return member
    return FlowMetricsWindow.TWENTY_FOUR_HOURS


def build_active_jobs_svg(report: FlowMetricsReport) -> str:
    """Build an accessible stacked-bar SVG of active jobs across the window.

    Args:
        report: Computed ``FlowMetricsReport`` containing ``active_series``.

    Returns:
        Self-contained inline SVG string with ``role="img"``, ``<title>``,
        and ``<desc>`` for screen-reader accessibility.

    Raises:
        None.
    """
    points = report.active_series
    width = 640
    height = 170
    pad_l = 32
    pad_r = 12
    pad_t = 16
    pad_b = 28
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    max_total = max(
        (
            p.running + p.pending + p.provisioning + p.blocked + p.cleanup
            for p in points
        ),
        default=0,
    )
    if max_total <= 0:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            'role="img" class="w-full max-w-full">'
            "<title>Active jobs over time</title>"
            f"<desc>No active jobs recorded in the {html.escape(report.window.value)} window.</desc>"
            f'<rect x="0" y="0" width="{width}" height="{height}" rx="8" fill="#0f172a"/>'
            f'<text x="{width / 2}" y="{height / 2}" text-anchor="middle" '
            'fill="#cbd5e1" font-size="13">No active jobs in selected window</text>'
            "</svg>"
        )

    bar_slot = plot_w / max(len(points), 1)
    bar_w = max(2.0, bar_slot - 3.0)
    rects: list[str] = []
    for idx, point in enumerate(points):
        x = pad_l + idx * bar_slot + 1.5
        y_cursor = pad_t + plot_h
        for field_name, _label, color in _ACTIVE_SERIES_COLORS:
            val = int(getattr(point, field_name))
            if val <= 0:
                continue
            seg_h = (val / max_total) * plot_h
            y_cursor -= seg_h
            rects.append(
                f'<rect x="{x:.1f}" y="{y_cursor:.1f}" width="{bar_w:.1f}" '
                f'height="{seg_h:.1f}" fill="{color}" rx="1"/>'
            )

    legend_items: list[str] = []
    lx = pad_l
    for _field, label, color in _ACTIVE_SERIES_COLORS:
        legend_items.append(
            f'<rect x="{lx}" y="{height - 16}" width="10" height="10" fill="{color}" rx="2"/>'
            f'<text x="{lx + 14}" y="{height - 7}" fill="#cbd5e1" font-size="11">{label}</text>'
        )
        lx += 96

    window_label = html.escape(report.window.value)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        'role="img" class="w-full max-w-full">'
        f"<title>Active jobs over {window_label}</title>"
        f"<desc>Stacked bar chart of non-terminal job counts over the last {window_label}. "
        f"Peak concurrent active jobs: {max_total}.</desc>"
        f'<rect x="0" y="0" width="{width}" height="{height}" rx="8" fill="#0f172a"/>'
        f'<text x="{pad_l - 6}" y="{pad_t + 10}" text-anchor="end" fill="#cbd5e1" font-size="10">{max_total}</text>'
        f'<text x="{pad_l - 6}" y="{pad_t + plot_h}" text-anchor="end" fill="#cbd5e1" font-size="10">0</text>'
        f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{width - pad_r}" y2="{pad_t + plot_h}" stroke="#334155"/>'
        + "".join(rects)
        + "".join(legend_items)
        + "</svg>"
    )


def _render_latency_card(title: str, stats: LatencyStats) -> None:
    """Render a WCAG-friendly summary card for a latency distribution."""
    with ui.card().classes(
        "flex-1 min-w-[260px] bg-slate-900 border border-slate-700 p-4"
    ):
        ui.label(title).classes("text-sm font-semibold text-slate-100 mb-2")
        render_kv_strip(
            [
                ("Samples", str(stats.count)),
                ("Min", _format_duration(stats.min_s)),
                ("Mean", _format_duration(stats.mean_s)),
                ("p50", _format_duration(stats.p50_s)),
                ("p95", _format_duration(stats.p95_s)),
                ("p99", _format_duration(stats.p99_s)),
                ("Max", _format_duration(stats.max_s)),
            ],
            ui_mod=ui,
        )


def render_flow_metrics_tab(
    jobs: Sequence[JobSpec],
    *,
    history_state: HistoryUIState,
    is_admin_view: bool,
    on_refresh: Callable[[], None],
) -> None:
    """Render the Flow Metrics tab inside History Explorer.

    Args:
        jobs: RBAC-scoped list of ``JobSpec`` records visible to the caller.
        history_state: History Explorer UI state storing ``flow_window``.
        is_admin_view: When ``True``, displays cluster-wide worker lifetime table.
        on_refresh: Callback invoked when the user selects a new time window.

    Returns:
        None.

    Raises:
        None.
    """
    window = _resolve_window(history_state.flow_window)
    report = build_flow_metrics_report(
        jobs,
        window=window,
        scope="cluster" if is_admin_view else "user",
        include_workers=is_admin_view,
    )

    with ui.row().classes("w-full items-center flex-wrap gap-2 mt-2"):
        ui.label("Window:").classes("text-xs text-slate-300 font-medium")
        for value, label in _WINDOW_OPTIONS:

            def _select(val: str = value) -> None:
                history_state.flow_window = val
                on_refresh()

            ui.button(
                label,
                on_click=_select,
                color="primary" if window.value == value else "grey-8",
            ).props(f'size="sm" aria-label="Flow metrics window {label}"')

    with ui.row().classes("w-full flex-wrap gap-3 mt-3"):
        _render_latency_card("Pending (Queue Wait) Latency", report.pending_latency)
        _render_latency_card("Running (Execution) Latency", report.running_latency)

    with ui.card().classes("w-full bg-slate-900 border border-slate-700 p-4 mt-3"):
        ui.label(f"Active Jobs Over Time ({window.value})").classes(
            "text-sm font-semibold text-slate-100 mb-2"
        )
        ui.html(build_active_jobs_svg(report))

    with ui.card().classes("w-full bg-slate-900 border border-slate-700 p-4 mt-3"):
        ui.label("Terminal Outcome Breakdown").classes(
            "text-sm font-semibold text-slate-100 mb-2"
        )
        t = report.terminal
        render_kv_strip(
            [
                ("Total", str(t.total)),
                ("Completed", str(t.completed)),
                ("Failed", str(t.failed)),
                ("Cancelled", str(t.cancelled)),
                ("Timed Out", str(t.timed_out)),
                ("Preempted", str(t.preempted)),
            ],
            ui_mod=ui,
        )

    if is_admin_view:
        with ui.card().classes("w-full bg-slate-900 border border-slate-700 p-4 mt-3"):
            ui.label("Worker Lifetimes & Idle Time").classes(
                "text-sm font-semibold text-slate-100 mb-2"
            )
            if not report.workers:
                ui.label("No worker executions recorded in this window.").classes(
                    "text-xs text-slate-300"
                )
            else:
                rows = [
                    {
                        "worker_id": w.worker_id,
                        "jobs_executed": w.jobs_executed,
                        "lifetime": _format_duration(w.lifetime_s),
                        "busy": _format_duration(w.busy_s),
                        "idle": _format_duration(w.idle_s),
                        "idle_pct": f"{w.idle_pct:.1f}%",
                    }
                    for w in report.workers
                ]
                create_responsive_table(
                    columns=WORKER_LIFETIME_COLUMNS,
                    rows=rows,
                    row_key="worker_id",
                    ui_mod=ui,
                )


__all__ = [
    "build_active_jobs_svg",
    "render_flow_metrics_tab",
    "WORKER_LIFETIME_COLUMNS",
]
