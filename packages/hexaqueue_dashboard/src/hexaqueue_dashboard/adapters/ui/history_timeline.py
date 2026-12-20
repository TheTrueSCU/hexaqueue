"""Gantt-style Activity Timeline builder and ECharts renderer for History Explorer.

Notes/Architectural Intent:
    Encodes per-job lifecycle segments (pending, running, voluntary hold,
    preemption/re-queue, and terminal outcome markers) grouped by parent run_id
    with subtle alternating run bands, interactive dataZoom, hover tooltips,
    and click handlers wired to Job and Run inspection drawers.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from nicegui import ui

from hexaqueue_core.domain.job import JobLifecycleEvent, JobSpec
from hexaqueue_core.domain.lifecycle import JobState, TerminalOutcome
from hexaqueue_dashboard.adapters.ui.inspection_drawer import (
    open_job_inspection_drawer,
    open_run_inspection_drawer,
)
from hexaqueue_dashboard.adapters.ui.state import DrawerUIState, HistoryUIState
from hexaqueue_server.domain.models import RunStatusReport

_SEGMENT_KIND_CODE: dict[str, int] = {
    "pending": 0,
    "running": 1,
    "hold": 2,
}

_SEGMENT_COLORS: dict[int, str] = {
    0: "#38bdf8",  # Pending (sky-400)
    1: "#10b981",  # Running (emerald-500)
    2: "#f59e0b",  # Voluntary Hold (amber-500)
}

_TERMINAL_OUTCOME_COLORS: dict[str, str] = {
    "COMPLETED": "#10b981",
    "SUCCEEDED": "#10b981",
    "FAILED": "#ef4444",
    "CANCELLED": "#f59e0b",
    "TIMED_OUT": "#f97316",
    "PREEMPTED": "#c084fc",
}

_RENDER_GANTT_ITEM_JS = (
    "function(params, api) { return window.hqRenderGanttItem(params, api); }"
)

_TOOLTIP_FORMATTER_JS = (
    "function(params) { return window.hqFormatGanttTooltip(params); }"
)


def timeline_default_date_window(now: datetime | None = None) -> tuple[str, str]:
    """Return default ``(date_from, date_to)`` strings covering the past 48 hours.

    Args:
        now: Optional reference UTC datetime (defaults to ``datetime.now(UTC)``).

    Returns:
        Tuple of ``(YYYY-MM-DD, YYYY-MM-DD)`` strings for 48h ago through today.
    """
    ref = now or datetime.now(UTC)
    start = ref - timedelta(hours=48)
    return start.strftime("%Y-%m-%d"), ref.strftime("%Y-%m-%d")


def _to_ms(dt: datetime) -> int:
    """Convert a datetime (naive assumed UTC) to epoch milliseconds."""
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return int(aware.timestamp() * 1000)


def _classify_event_kind(ev: JobLifecycleEvent) -> str | None:
    """Map a JobLifecycleEvent state to a timeline segment kind."""
    if ev.state in (JobState.SUBMITTED, JobState.PENDING, JobState.PROVISIONING):
        return "pending"
    if ev.state in (JobState.RUNNING, JobState.CLEANUP):
        return "running"
    if ev.state == JobState.BLOCKED:
        return "hold"
    return None


def _is_preemption_transition(
    prev_ev: JobLifecycleEvent | None, cur_ev: JobLifecycleEvent
) -> bool:
    """Return True if transitioning to ``cur_ev`` represents a preemption event."""
    reason = (cur_ev.reason or "").lower()
    if cur_ev.outcome == TerminalOutcome.PREEMPTED or "preempt" in reason:
        return True
    return (
        prev_ev is not None
        and prev_ev.state in (JobState.RUNNING, JobState.CLEANUP)
        and cur_ev.state == JobState.PENDING
    )


def _segments_from_events(
    job: JobSpec,
    end_ref: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build sequential segments and preemption markers from ``job.lifecycle_events``."""
    events = sorted(job.lifecycle_events, key=lambda e: e.timestamp)
    segments: list[dict[str, Any]] = []
    preemptions: list[dict[str, Any]] = []
    workers: list[str] = []

    if events:
        first_kind = _classify_event_kind(events[0])
        created_ms = _to_ms(job.created_at)
        first_ms = _to_ms(events[0].timestamp)
        if first_kind != "pending" and first_ms > created_ms:
            segments.append(
                {
                    "kind": "pending",
                    "start_ms": created_ms,
                    "end_ms": first_ms,
                    "worker_id": None,
                    "reason": None,
                }
            )

    for idx, ev in enumerate(events):
        if ev.worker_id and ev.worker_id not in workers:
            workers.append(ev.worker_id)
        prev_ev = events[idx - 1] if idx > 0 else None
        if _is_preemption_transition(prev_ev, ev):
            preemptions.append({"ts_ms": _to_ms(ev.timestamp), "reason": ev.reason})

        kind = _classify_event_kind(ev)
        if kind is None:
            continue
        next_ts = (
            events[idx + 1].timestamp
            if idx + 1 < len(events)
            else (job.completed_at if job.state == JobState.DONE else end_ref)
        )
        start_ms = _to_ms(ev.timestamp)
        end_ms = max(start_ms, _to_ms(next_ts or end_ref))
        segments.append(
            {
                "kind": kind,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "worker_id": ev.worker_id
                or (job.assigned_worker_id if kind == "running" else None),
                "reason": ev.reason,
            }
        )
    return segments, preemptions


def _segments_from_legacy_timestamps(
    job: JobSpec,
    end_ref: datetime,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fallback segment builder for legacy JobSpec records lacking ``lifecycle_events``."""
    segments: list[dict[str, Any]] = []
    preemptions: list[dict[str, Any]] = []
    created_ms = _to_ms(job.created_at)
    terminal_dt = (
        job.completed_at or job.updated_at if job.state == JobState.DONE else end_ref
    )
    terminal_ms = max(created_ms, _to_ms(terminal_dt))

    if job.running_at is not None:
        started_ms = max(created_ms, _to_ms(job.running_at))
        segments.append(
            {
                "kind": "pending",
                "start_ms": created_ms,
                "end_ms": started_ms,
                "worker_id": None,
                "reason": None,
            }
        )
        segments.append(
            {
                "kind": "running",
                "start_ms": started_ms,
                "end_ms": max(started_ms, terminal_ms),
                "worker_id": job.assigned_worker_id,
                "reason": None,
            }
        )
    elif job.state == JobState.BLOCKED:
        segments.append(
            {
                "kind": "hold",
                "start_ms": created_ms,
                "end_ms": terminal_ms,
                "worker_id": None,
                "reason": job.status.reason,
            }
        )
    else:
        segments.append(
            {
                "kind": "pending",
                "start_ms": created_ms,
                "end_ms": terminal_ms,
                "worker_id": None,
                "reason": None,
            }
        )

    if job.outcome == TerminalOutcome.PREEMPTED or job.priority_bonus > 0:
        preemptions.append(
            {"ts_ms": terminal_ms, "reason": job.status.reason or "Preempted"}
        )
    return segments, preemptions


def build_job_timeline_segments(
    job: JobSpec,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute multi-segment lifecycle spans, preemptions, terminal marker, and stats.

    Args:
        job: JobSpec record to encode.
        now: Optional reference UTC datetime for still-active jobs.

    Returns:
        Dictionary with ``segments``, ``preemptions``, ``terminal``, and ``stats``.
    """
    end_ref = now or datetime.now(UTC)
    if job.lifecycle_events:
        segments, preemptions = _segments_from_events(job, end_ref)
    else:
        segments, preemptions = _segments_from_legacy_timestamps(job, end_ref)

    pending_ms = sum(
        s["end_ms"] - s["start_ms"] for s in segments if s["kind"] == "pending"
    )
    run_ms = sum(
        s["end_ms"] - s["start_ms"] for s in segments if s["kind"] == "running"
    )
    hold_segs = [s for s in segments if s["kind"] == "hold"]
    hold_ms = sum(s["end_ms"] - s["start_ms"] for s in hold_segs)

    workers: list[str] = []
    for seg in segments:
        wid = seg.get("worker_id")
        if wid and wid not in workers:
            workers.append(str(wid))
    if job.assigned_worker_id and job.assigned_worker_id not in workers:
        workers.append(job.assigned_worker_id)

    terminal: dict[str, Any] | None = None
    if job.state == JobState.DONE and job.outcome is not None:
        term_dt = job.completed_at or job.updated_at
        terminal = {"ts_ms": _to_ms(term_dt), "outcome": str(job.outcome)}

    return {
        "segments": segments,
        "preemptions": preemptions,
        "terminal": terminal,
        "stats": {
            "pending_s": round(pending_ms / 1000.0, 1),
            "run_s": round(run_ms / 1000.0, 1),
            "hold_s": round(hold_ms / 1000.0, 1),
            "hold_count": len(hold_segs),
            "preempt_count": len(preemptions),
            "workers": workers,
        },
    }


def _group_jobs_by_run(
    jobs: list[JobSpec],
    *,
    max_runs: int | None = None,
) -> tuple[list[JobSpec], list[tuple[str, int, int]]]:
    """Order jobs grouped by ``run_id`` and return ``(ordered_jobs, run_bands)``."""
    by_run: dict[str, list[JobSpec]] = {}
    for job in jobs:
        by_run.setdefault(job.run_id, []).append(job)

    run_order = sorted(
        by_run.keys(),
        key=lambda rid: min(j.created_at for j in by_run[rid]),
        reverse=True,
    )
    if max_runs is not None and max_runs > 0:
        run_order = run_order[:max_runs]
    ordered: list[JobSpec] = []
    run_bands: list[tuple[str, int, int]] = []
    for rid in run_order:
        group = sorted(by_run[rid], key=lambda j: j.created_at)
        start_idx = len(ordered)
        ordered.extend(group)
        end_idx = len(ordered) - 1
        run_bands.append((rid, start_idx, end_idx))
    return ordered, run_bands


def _build_run_band_areas(
    run_bands: list[tuple[str, int, int]],
    y_labels: list[str],
    runs_by_id: dict[str, RunStatusReport],
) -> list[list[dict[str, Any]]]:
    """Build ECharts markArea alternating background bands for each run group."""
    areas: list[list[dict[str, Any]]] = []
    for idx, (rid, start_i, end_i) in enumerate(run_bands):
        _ = runs_by_id.get(rid)
        bg = "rgba(56, 189, 248, 0.08)" if idx % 2 == 0 else "rgba(148, 163, 184, 0.04)"
        areas.append(
            [
                {
                    "name": f"Run: {rid}",
                    "yAxis": y_labels[start_i],
                    "itemStyle": {"color": bg},
                    "meta": {"run_id": rid},
                },
                {"yAxis": y_labels[end_i]},
            ]
        )
    return areas


def _parse_iso_ms(raw: Any) -> int | None:
    """Parse an ISO-8601 timestamp string or datetime into epoch milliseconds."""
    if isinstance(raw, datetime):
        return _to_ms(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return _to_ms(parsed)
    return None


def _build_maintenance_band_areas(
    maintenance_windows: list[dict[str, Any]] | None,
    *,
    now: datetime | None = None,
) -> list[list[dict[str, Any]]]:
    """Build translucent vertical red ECharts markArea bands for cluster restarts."""
    if not maintenance_windows:
        return []
    fallback_end_ms = _to_ms(now or datetime.now(UTC))
    areas: list[list[dict[str, Any]]] = []
    for win in maintenance_windows:
        start_ms = _parse_iso_ms(win.get("started_at"))
        if start_ms is None:
            continue
        end_ms = _parse_iso_ms(win.get("ended_at")) or max(start_ms, fallback_end_ms)
        label = str(win.get("reason") or "Maintenance / Restart")
        areas.append(
            [
                {
                    "name": f"Maintenance: {label}",
                    "xAxis": start_ms,
                    "itemStyle": {"color": "rgba(239, 68, 68, 0.16)"},
                    "meta": {"kind": "maintenance", **win},
                },
                {"xAxis": end_ms},
            ]
        )
    return areas


def build_history_timeline_option(
    jobs: list[JobSpec],
    runs: list[RunStatusReport],
    *,
    now: datetime | None = None,
    max_runs: int | None = 10,
    maintenance_windows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build an ECharts Gantt activity timeline option for filtered historical jobs.

    Args:
        jobs: Filtered JobSpec records to render.
        runs: Available RunStatusReport records for run name/metadata lookup.
        now: Optional reference UTC datetime for active jobs.
        max_runs: Maximum number of most-recent runs to display (``None`` for all).
        maintenance_windows: Optional cluster restart/maintenance windows rendered
            as translucent vertical red bands.

    Returns:
        ECharts option dictionary suitable for ``ui.echart(...)``.
    """
    ordered_jobs, run_bands = _group_jobs_by_run(jobs, max_runs=max_runs)
    runs_by_id = {r.run_id: r for r in runs}
    y_labels = [f"{j.name} ({j.id[:8]})" for j in ordered_jobs]

    gantt_data: list[dict[str, Any]] = []
    preempt_points: list[dict[str, Any]] = []
    terminal_points: list[dict[str, Any]] = []

    for y_idx, job in enumerate(ordered_jobs):
        encoded = build_job_timeline_segments(job, now=now)
        stats = encoded["stats"]
        term = encoded["terminal"]
        meta = {
            "job_id": job.id,
            "job_name": job.name,
            "run_id": job.run_id,
            "state": str(job.state),
            "outcome": term["outcome"] if term else None,
            **stats,
        }
        for seg in encoded["segments"]:
            code = _SEGMENT_KIND_CODE.get(seg["kind"], 0)
            gantt_data.append(
                {
                    "value": [y_idx, seg["start_ms"], seg["end_ms"], code],
                    "itemStyle": {"color": _SEGMENT_COLORS.get(code, "#94a3b8")},
                    "meta": meta,
                }
            )
        for p in encoded["preemptions"]:
            preempt_points.append(
                {
                    "value": [p["ts_ms"], y_idx],
                    "meta": meta,
                }
            )
        if term is not None:
            color = _TERMINAL_OUTCOME_COLORS.get(term["outcome"], "#94a3b8")
            terminal_points.append(
                {
                    "value": [term["ts_ms"], y_idx],
                    "itemStyle": {"color": color},
                    "meta": meta,
                }
            )

    mark_areas = [
        *_build_run_band_areas(run_bands, y_labels, runs_by_id),
        *_build_maintenance_band_areas(maintenance_windows, now=now),
    ]
    needs_y_zoom = len(ordered_jobs) > 25
    data_zoom: list[dict[str, Any]] = [
        {"type": "inside", "xAxisIndex": 0, "filterMode": "weakFilter"},
        {"type": "slider", "xAxisIndex": 0, "height": 22, "bottom": 8},
    ]
    if needs_y_zoom:
        data_zoom.extend(
            [
                {
                    "type": "inside",
                    "yAxisIndex": 0,
                    "startValue": 0,
                    "endValue": 24,
                    "zoomOnMouseWheel": False,
                    "moveOnMouseWheel": True,
                },
                {
                    "type": "slider",
                    "yAxisIndex": 0,
                    "width": 14,
                    "right": 8,
                    "startValue": 0,
                    "endValue": 24,
                },
            ]
        )
    return {
        "backgroundColor": "transparent",
        "tooltip": {
            "trigger": "item",
            ":formatter": _TOOLTIP_FORMATTER_JS,
        },
        "dataZoom": data_zoom,
        "grid": {
            "left": 180,
            "right": 44 if needs_y_zoom else 32,
            "top": 28,
            "bottom": 52,
        },
        "xAxis": {
            "type": "time",
            "axisLabel": {"color": "#cbd5e1"},
            "splitLine": {"lineStyle": {"color": "rgba(148, 163, 184, 0.15)"}},
        },
        "yAxis": {
            "type": "category",
            "data": y_labels,
            "inverse": True,
            "axisLabel": {"color": "#e2e8f0", "fontSize": 11},
        },
        "series": [
            {
                "name": "Lifecycle",
                "type": "custom",
                ":renderItem": _RENDER_GANTT_ITEM_JS,
                "encode": {"x": [1, 2], "y": 0},
                "data": gantt_data,
                "markArea": {"silent": False, "data": mark_areas},
            },
            {
                "name": "Preemptions",
                "type": "scatter",
                "symbol": "diamond",
                "symbolSize": 12,
                "itemStyle": {"color": "#c084fc"},
                "data": preempt_points,
                "z": 5,
            },
            {
                "name": "Terminal",
                "type": "scatter",
                "symbol": "circle",
                "symbolSize": 10,
                "data": terminal_points,
                "z": 6,
            },
        ],
    }


def _extract_click_meta(ev: object) -> dict[str, Any]:
    """Extract ``meta`` dictionary from a NiceGUI EChart click event."""
    data = getattr(ev, "data", None)
    if isinstance(data, dict):
        meta = data.get("meta")
        if isinstance(meta, dict):
            return meta
    args = getattr(ev, "args", None)
    if isinstance(args, dict):
        raw_data = args.get("data")
        if isinstance(raw_data, dict) and isinstance(raw_data.get("meta"), dict):
            return dict(raw_data["meta"])
    return {}


def render_history_timeline_tab(
    pipeline: ExecutionPipeline,
    identity: Identity,
    filtered_jobs: list[JobSpec],
    all_jobs: list[JobSpec],
    runs: list[RunStatusReport],
    drawer_state: DrawerUIState | None = None,
    *,
    history_state: HistoryUIState | None = None,
    on_mutated: Callable[[], Awaitable[None]] | None = None,
    on_filter_run: Callable[[str], None] | None = None,
    on_refresh: Callable[[], None] | None = None,
    maintenance_windows: list[dict[str, Any]] | None = None,
) -> None:
    """Render the History Explorer Activity Timeline / Gantt tab.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        filtered_jobs: Filtered JobSpec list matching current History Explorer filters.
        all_jobs: Full JobSpec list for slide-over context.
        runs: Available RunStatusReport history.
        drawer_state: Optional DrawerUIState for opening inspection drawers.
        history_state: Optional HistoryUIState storing the windowed timeline run limit.
        on_mutated: Optional async callback invoked after lifecycle mutations.
        on_filter_run: Optional callback to filter the jobs table to a run ID.
        on_refresh: Optional callback to re-render the timeline tab after loading more runs.
        maintenance_windows: Optional cluster restart/maintenance windows rendered
            as translucent vertical red bands.
    """
    if not filtered_jobs:
        ui.label("No jobs match the selected timeline filters.").classes(
            "text-sm text-slate-300 mt-4"
        )
        return

    with ui.row().classes("w-full items-center flex-wrap gap-4 mt-3 text-xs font-mono"):
        ui.label("■ Pending").classes("text-sky-400")
        ui.label("■ Running").classes("text-emerald-400")
        ui.label("■ Voluntary Hold").classes("text-amber-400")
        ui.label("◆ Preempted").classes("text-purple-400")
        ui.label("● Terminal Outcome").classes("text-slate-200")
        ui.label("▮ Maintenance").classes("text-red-400")

    runs_by_id = {r.run_id: r for r in runs}
    jobs_by_id = {j.id: j for j in all_jobs}
    total_runs = len({j.run_id for j in filtered_jobs})
    run_limit = history_state.timeline_run_limit if history_state is not None else 10
    ordered_jobs, run_bands = _group_jobs_by_run(filtered_jobs, max_runs=run_limit)

    async def _open_run(run_id: str) -> None:
        run_rep = runs_by_id.get(run_id)
        if run_rep is not None:
            await open_run_inspection_drawer(
                pipeline,
                identity,
                run_rep,
                all_jobs=all_jobs,
                on_mutated=on_mutated,
                on_filter_run=on_filter_run,
                drawer_state=drawer_state,
            )

    if total_runs > len(run_bands):

        def _load_more_timeline_runs() -> None:
            if history_state is not None:
                history_state.timeline_run_limit += 10
            if on_refresh is not None:
                on_refresh()

        with ui.row().classes("w-full items-center flex-wrap gap-3 mt-2"):
            ui.label(
                f"Showing latest {len(run_bands)} of {total_runs} runs ({len(ordered_jobs)} jobs)"
            ).classes("text-xs text-amber-300")
            if history_state is not None and on_refresh is not None:
                ui.button(
                    f"Load More Runs (+10) — showing {len(run_bands)} of {total_runs}",
                    on_click=_load_more_timeline_runs,
                    icon="expand_more",
                ).props(
                    'dense size="sm" color="primary" aria-label="Load more timeline runs"'
                )

    with ui.row().classes("w-full items-center flex-wrap gap-2 mt-2"):
        ui.label("Runs:").classes("text-xs text-slate-400")
        for rid, start_i, end_i in run_bands:
            count = end_i - start_i + 1
            ui.button(
                f"{rid} ({count})",
                on_click=lambda _rid=rid: _open_run(_rid),
            ).props(
                f'dense outline size="xs" color="info" aria-label="Inspect run {rid}"'
            )

    option = build_history_timeline_option(
        filtered_jobs,
        runs,
        max_runs=run_limit,
        maintenance_windows=maintenance_windows,
    )
    visible_rows = min(len(ordered_jobs), 25)
    height_px = max(300, min(720, 110 + visible_rows * 26))

    async def _on_chart_click(ev: object) -> None:
        meta = _extract_click_meta(ev)
        job_id = meta.get("job_id")
        if isinstance(job_id, str) and job_id in jobs_by_id:
            job = jobs_by_id[job_id]
            await open_job_inspection_drawer(
                pipeline,
                identity,
                job,
                run_report=runs_by_id.get(job.run_id),
                all_jobs=all_jobs,
                on_mutated=on_mutated,
                on_filter_run=on_filter_run,
                drawer_state=drawer_state,
            )
            return
        run_id = meta.get("run_id")
        if isinstance(run_id, str):
            await _open_run(run_id)

    ui.echart(
        option,
        on_point_click=_on_chart_click,
        on_click=_on_chart_click,
    ).classes("w-full mt-2").style(f"height: {height_px}px")


__all__ = [
    "build_history_timeline_option",
    "build_job_timeline_segments",
    "render_history_timeline_tab",
    "timeline_default_date_window",
]
