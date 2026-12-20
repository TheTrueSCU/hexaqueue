"""History Explorer analytics, duration histograms, and outcome breakdown SVGs.

Notes/Architectural Intent:
    Operates purely on the already-filtered historical record sequence so
    duration histograms and failure analytics remain synchronized with
    search, status, owner, and date bounds without extra server queries.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from hexastack_ui.adapters.nicegui import render_kv_strip
from nicegui import ui

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_dashboard.adapters.ui.status import (
    resolve_job_display_status,
    resolve_run_display_status,
)
from hexaqueue_server.domain.models import RunStatusReport

_DURATION_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("<10s", 0.0, 10.0),
    ("10-60s", 10.0, 60.0),
    ("1-5m", 60.0, 300.0),
    ("5-15m", 300.0, 900.0),
    ("15m+", 900.0, float("inf")),
)

_OUTCOME_ORDER: tuple[tuple[str, str], ...] = (
    ("Completed", "#10b981"),
    ("Failed", "#ef4444"),
    ("Cancelled", "#f59e0b"),
    ("Timed Out", "#f97316"),
    ("Active", "#38bdf8"),
)


def _record_duration_seconds(record: RunStatusReport | JobSpec) -> float | None:
    created = getattr(record, "created_at", None)
    updated = getattr(record, "updated_at", None)
    if isinstance(created, datetime) and isinstance(updated, datetime):
        return max(0.0, (updated - created).total_seconds())
    return None


def _classify_outcome(status_text: str) -> str:
    upper = status_text.strip().upper()
    if upper in ("COMPLETED", "SUCCEEDED"):
        return "Completed"
    if upper == "FAILED":
        return "Failed"
    if upper == "CANCELLED":
        return "Cancelled"
    if upper == "TIMED_OUT":
        return "Timed Out"
    return "Active"


def compute_history_analytics(
    records: Sequence[RunStatusReport | JobSpec],
    *,
    is_runs: bool,
) -> dict[str, Any]:
    """Aggregate duration distribution and terminal outcome counts for history records.

    Args:
        records: Filtered RunStatusReport or JobSpec sequence.
        is_runs: Whether ``records`` are ``RunStatusReport`` items (vs ``JobSpec``).

    Returns:
        Dictionary containing ``total``, ``avg_duration_s``, ``p95_duration_s``,
        ``failure_rate_pct``, ``duration_buckets``, and ``outcome_counts``.

    Notes/Architectural Intent:
        Operates purely on the already-filtered historical record sequence so
        duration histograms and failure analytics remain synchronized with
        search, status, owner, and date bounds without extra server queries.
    """
    _ = is_runs
    durations: list[float] = []
    bucket_counts: dict[str, int] = {label: 0 for label, _, _ in _DURATION_BUCKETS}
    outcome_counts: dict[str, int] = {name: 0 for name, _ in _OUTCOME_ORDER}

    for rec in records:
        dur = _record_duration_seconds(rec)
        if dur is not None:
            durations.append(dur)
            for label, low, high in _DURATION_BUCKETS:
                if low <= dur < high:
                    bucket_counts[label] += 1
                    break
        status_str = (
            resolve_run_display_status(rec)
            if isinstance(rec, RunStatusReport)
            else resolve_job_display_status(rec)
        )
        outcome_counts[_classify_outcome(status_str)] += 1

    durations.sort()
    avg_dur = (sum(durations) / len(durations)) if durations else 0.0
    p95_idx = min(len(durations) - 1, int(0.95 * len(durations))) if durations else 0
    p95_dur = durations[p95_idx] if durations else 0.0
    terminal_total = (
        outcome_counts["Completed"]
        + outcome_counts["Failed"]
        + outcome_counts["Cancelled"]
        + outcome_counts["Timed Out"]
    )
    failure_total = outcome_counts["Failed"] + outcome_counts["Timed Out"]
    failure_rate = (failure_total / terminal_total * 100.0) if terminal_total else 0.0

    return {
        "total": len(records),
        "avg_duration_s": round(avg_dur, 1),
        "p95_duration_s": round(p95_dur, 1),
        "failure_rate_pct": round(failure_rate, 1),
        "duration_buckets": [
            (label, bucket_counts[label]) for label, _, _ in _DURATION_BUCKETS
        ],
        "outcome_counts": outcome_counts,
    }


def build_history_duration_histogram_svg(
    bucket_counts: list[tuple[str, int]],
) -> str:
    """Build an accessible inline SVG duration histogram for historical records.

    Args:
        bucket_counts: Ordered ``(bucket_label, count)`` pairs.

    Returns:
        Inline SVG markup string with WCAG 2.1 AA contrast and ARIA label.
    """
    max_count = max((count for _, count in bucket_counts), default=1) or 1
    bars: list[str] = []
    width, height = 340, 118
    plot_top, plot_h = 22, 68
    slot_w = (width - 28) / max(1, len(bucket_counts))
    bar_w = max(24.0, slot_w - 14.0)

    for idx, (label, count) in enumerate(bucket_counts):
        x = 14.0 + idx * slot_w + (slot_w - bar_w) / 2.0
        bar_h = (count / max_count) * plot_h if count > 0 else 2.0
        y = plot_top + plot_h - bar_h
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" '
            f'height="{bar_h:.1f}" rx="3" fill="#38bdf8"/>'
            f'<text x="{x + bar_w / 2.0:.1f}" y="{y - 4:.1f}" '
            'text-anchor="middle" fill="#f8fafc" font-size="10" '
            f'font-family="monospace">{count}</text>'
            f'<text x="{x + bar_w / 2.0:.1f}" y="{height - 10}" '
            'text-anchor="middle" fill="#cbd5e1" font-size="10" '
            f'font-family="monospace">{label}</text>'
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        'role="img" aria-label="Duration distribution histogram" '
        'style="width:100%;height:auto;background:#0f172a;border-radius:6px;">'
        "<title>Duration distribution histogram</title>"
        '<text x="12" y="15" fill="#f8fafc" font-size="11" font-weight="600" '
        'font-family="sans-serif">Duration Distribution</text>'
        f"{''.join(bars)}"
        "</svg>"
    )


def build_history_outcome_svg(outcome_counts: dict[str, int]) -> str:
    """Build an accessible inline SVG outcome & failure breakdown bar chart.

    Args:
        outcome_counts: Mapping of outcome label to record count.

    Returns:
        Inline SVG markup string with WCAG 2.1 AA contrast and ARIA label.
    """
    max_count = max(outcome_counts.values(), default=1) or 1
    width, height = 340, 118
    rows_svg: list[str] = []
    bar_max_w = 175.0
    for idx, (label, color) in enumerate(_OUTCOME_ORDER):
        count = outcome_counts.get(label, 0)
        y = 26 + idx * 17
        bar_w = (count / max_count) * bar_max_w if count > 0 else 2.0
        rows_svg.append(
            f'<text x="12" y="{y + 9}" fill="#e2e8f0" font-size="10" '
            f'font-family="sans-serif">{label}</text>'
            f'<rect x="92" y="{y}" width="{bar_w:.1f}" height="10" rx="2" fill="{color}"/>'
            f'<text x="{92 + bar_w + 6:.1f}" y="{y + 9}" fill="#f8fafc" '
            f'font-size="10" font-family="monospace">{count}</text>'
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        'role="img" aria-label="Outcome and failure breakdown chart" '
        'style="width:100%;height:auto;background:#0f172a;border-radius:6px;">'
        "<title>Outcome and failure breakdown chart</title>"
        '<text x="12" y="15" fill="#f8fafc" font-size="11" font-weight="600" '
        'font-family="sans-serif">Outcome Breakdown</text>'
        f"{''.join(rows_svg)}"
        "</svg>"
    )


def _render_history_analytics(
    records: Sequence[RunStatusReport | JobSpec],
    *,
    is_runs: bool,
) -> None:
    """Render KPI summary strip and inline SVG charts above history tables."""
    analytics = compute_history_analytics(records, is_runs=is_runs)
    dur_svg = build_history_duration_histogram_svg(analytics["duration_buckets"])
    out_svg = build_history_outcome_svg(analytics["outcome_counts"])
    with ui.card().classes("w-full p-3 mt-2 bg-slate-900"):
        render_kv_strip(
            [
                ("Filtered", analytics["total"]),
                ("Avg Duration", f"{analytics['avg_duration_s']:.1f}s"),
                ("P95", f"{analytics['p95_duration_s']:.1f}s"),
                ("Failure Rate", f"{analytics['failure_rate_pct']:.1f}%"),
            ],
            extra_classes="mb-2",
            label_classes="text-slate-400",
            value_classes="text-slate-200 font-semibold",
            ui_mod=ui,
        )
        hist_html = ui.html(
            '<div class="grid grid-cols-1 md:grid-cols-2 gap-3 w-full">'
            f"{dur_svg}{out_svg}"
            "</div>",
            sanitize=False,
        )
        if hist_html is not None and hasattr(hist_html, "classes"):
            hist_html.classes("w-full max-w-full")


__all__ = [
    "_render_history_analytics",
    "build_history_duration_histogram_svg",
    "build_history_outcome_svg",
    "compute_history_analytics",
]
