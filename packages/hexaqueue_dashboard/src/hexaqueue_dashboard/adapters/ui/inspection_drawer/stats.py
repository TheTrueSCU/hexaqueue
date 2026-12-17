"""Duration and job summary statistics for run and group drawers."""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from nicegui import ui

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState
from hexaqueue_dashboard.adapters.ui.status import (
    STATUS_BADGE_COLORS,
    resolve_job_display_status,
)


@dataclass(frozen=True)
class DurationStats:
    """Aggregate summary statistics for a sequence of durations in seconds.

    Args:
        count: Number of duration samples included.
        min_seconds: Minimum observed duration, or ``None`` if empty.
        avg_seconds: Arithmetic mean duration, or ``None`` if empty.
        median_seconds: Median (p50) duration, or ``None`` if empty.
        p95_seconds: 95th percentile duration (linear interpolation), or ``None``.
        max_seconds: Maximum observed duration, or ``None`` if empty.
    """

    count: int
    min_seconds: float | None = None
    avg_seconds: float | None = None
    median_seconds: float | None = None
    p95_seconds: float | None = None
    max_seconds: float | None = None


@dataclass(frozen=True)
class JobsSummaryStats:
    """Aggregate job status counts and pending/run duration distributions.

    Args:
        total: Total number of jobs evaluated.
        completed: Count of completed/succeeded jobs.
        running: Count of actively executing jobs (running/cleanup/provisioning).
        pending: Count of queued/submitted/held jobs awaiting dispatch.
        failed: Count of failed/timed-out/blocked jobs.
        cancelled: Count of cancelled/preempted jobs.
        active: Combined count of non-terminal running + pending jobs.
        elapsed_seconds: Wall-clock span across job creation and updates.
        pending_time: Distribution of queue wait times (``created_at`` -> ``running_at``/``now``).
        run_time: Distribution of execution durations (``running_at`` -> ``completed_at``/``now``).
    """

    total: int
    completed: int
    running: int
    pending: int
    failed: int
    cancelled: int
    active: int
    elapsed_seconds: float
    pending_time: DurationStats
    run_time: DurationStats


def _as_utc(ts: datetime | None) -> datetime | None:
    """Normalize optional naive or timezone-aware datetime to UTC."""
    if ts is None:
        return None
    if ts.tzinfo is None:
        return ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def _compute_duration_stats(samples: Sequence[float]) -> DurationStats:
    """Compute min, avg, median, p95, and max over duration samples in seconds."""
    if not samples:
        return DurationStats(count=0)
    ordered = sorted(samples)
    n = len(ordered)
    p95_idx = 0.95 * (n - 1)
    lo = math.floor(p95_idx)
    hi = math.ceil(p95_idx)
    p95 = ordered[lo] + (ordered[hi] - ordered[lo]) * (p95_idx - lo)
    return DurationStats(
        count=n,
        min_seconds=ordered[0],
        avg_seconds=sum(ordered) / n,
        median_seconds=float(statistics.median(ordered)),
        p95_seconds=p95,
        max_seconds=ordered[-1],
    )


def _fmt_duration(seconds: float | None) -> str:
    """Format an optional duration in seconds into a compact human-readable label."""
    if seconds is None:
        return "—"
    if seconds < 60.0:
        return f"{seconds:.1f}s"
    total_secs = round(seconds)
    if total_secs < 3600:
        mins, secs = divmod(total_secs, 60)
        return f"{mins}m {secs}s"
    hours, rem = divmod(total_secs, 3600)
    mins = rem // 60
    return f"{hours}h {mins}m"


_STATUS_BUCKET_MAP: dict[str, str] = {
    "COMPLETED": "completed",
    "SUCCEEDED": "completed",
    "FAILED": "failed",
    "TIMED_OUT": "failed",
    "BLOCKED": "failed",
    "PARTIALLY_FAILED": "failed",
    "RUNNING": "running",
    "CLEANUP": "running",
    "PROVISIONING": "running",
    "CANCELLED": "cancelled",
    "PREEMPTED": "cancelled",
}

_WAITING_STATES = frozenset(
    {
        JobState.SUBMITTED,
        JobState.BLOCKED,
        JobState.PENDING,
        JobState.PROVISIONING,
    }
)
_EXECUTING_STATES = frozenset({JobState.RUNNING, JobState.CLEANUP})


def _extract_job_durations(
    job: JobSpec,
    ref_now: datetime,
) -> tuple[datetime | None, datetime | None, float | None, float | None]:
    """Extract earliest/latest timestamps plus optional pending and run seconds."""
    created = _as_utc(getattr(job, "created_at", None))
    running_at = _as_utc(getattr(job, "running_at", None))
    completed_at = _as_utc(getattr(job, "completed_at", None))
    updated = _as_utc(getattr(job, "updated_at", None))

    candidates = [
        t for t in (updated, completed_at, running_at, created) if t is not None
    ]
    latest = max(candidates) if candidates else None

    pending_sec: float | None = None
    if created is not None:
        if running_at is not None:
            pending_sec = max(0.0, (running_at - created).total_seconds())
        elif job.state in _WAITING_STATES:
            pending_sec = max(0.0, (ref_now - created).total_seconds())

    run_sec: float | None = None
    if running_at is not None:
        if completed_at is not None:
            run_sec = max(0.0, (completed_at - running_at).total_seconds())
        elif job.state in _EXECUTING_STATES:
            run_sec = max(0.0, (ref_now - running_at).total_seconds())

    return created, latest, pending_sec, run_sec


def _compute_jobs_stats(
    jobs: Sequence[JobSpec],
    now: datetime | None = None,
) -> JobsSummaryStats:
    """Compute aggregate status counts and pending/run duration stats for jobs.

    Args:
        jobs: Sequence of JobSpec instances for a Run or Job Group.
        now: Optional UTC reference timestamp for in-flight pending/running jobs.

    Returns:
        ``JobsSummaryStats`` containing status counts and ``DurationStats`` for
        pending queue wait and active/completed execution run time.

    Notes/Architectural Intent:
        Shared pure-function helper backing both the Run and Job Group slide-over
        summary cards so metrics stay identical across views and easy to unit test.
    """
    ref_now = _as_utc(now) or datetime.now(UTC)
    counts = {
        "completed": 0,
        "failed": 0,
        "running": 0,
        "pending": 0,
        "cancelled": 0,
    }
    pending_samples: list[float] = []
    run_samples: list[float] = []
    created_times: list[datetime] = []
    latest_times: list[datetime] = []

    for job in jobs:
        bucket = _STATUS_BUCKET_MAP.get(resolve_job_display_status(job), "pending")
        counts[bucket] += 1
        created, latest, pending_sec, run_sec = _extract_job_durations(job, ref_now)
        if created is not None:
            created_times.append(created)
        if latest is not None:
            latest_times.append(latest)
        if pending_sec is not None:
            pending_samples.append(pending_sec)
        if run_sec is not None:
            run_samples.append(run_sec)

    elapsed_seconds = (
        max(0.0, (max(latest_times) - min(created_times)).total_seconds())
        if created_times and latest_times
        else 0.0
    )

    return JobsSummaryStats(
        total=len(jobs),
        completed=counts["completed"],
        running=counts["running"],
        pending=counts["pending"],
        failed=counts["failed"],
        cancelled=counts["cancelled"],
        active=counts["running"] + counts["pending"],
        elapsed_seconds=elapsed_seconds,
        pending_time=_compute_duration_stats(pending_samples),
        run_time=_compute_duration_stats(run_samples),
    )


def _render_duration_line(label: str, stats: DurationStats) -> None:
    """Render a high-contrast duration distribution summary line."""
    if stats.count == 0:
        summary = "no samples"
    else:
        summary = (
            f"min {_fmt_duration(stats.min_seconds)} | "
            f"avg {_fmt_duration(stats.avg_seconds)} | "
            f"med {_fmt_duration(stats.median_seconds)} | "
            f"p95 {_fmt_duration(stats.p95_seconds)} | "
            f"max {_fmt_duration(stats.max_seconds)} "
            f"(n={stats.count})"
        )
    ui.label(f"{label}: {summary}").classes("font-mono text-xs text-slate-100 mt-1")


def _render_jobs_stats_card(stats: JobsSummaryStats) -> None:
    """Render shared WCAG 2.1 AA high-contrast summary card for Run/Group drawers."""
    with ui.card().classes(
        "w-full bg-slate-800 border border-slate-600 rounded-lg p-3 mt-3"
    ):
        ui.label(f"Job Status & Timing Summary (Total: {stats.total})").classes(
            "text-xs font-semibold uppercase tracking-wide text-slate-200"
        )
        pills = [
            ("Completed", stats.completed, STATUS_BADGE_COLORS["COMPLETED"]),
            ("Running", stats.running, STATUS_BADGE_COLORS["RUNNING"]),
            ("Pending", stats.pending, STATUS_BADGE_COLORS["PENDING"]),
            ("Failed", stats.failed, STATUS_BADGE_COLORS["FAILED"]),
            ("Cancelled", stats.cancelled, STATUS_BADGE_COLORS["CANCELLED"]),
        ]
        with ui.row().classes("w-full flex-wrap gap-1.5 mt-2"):
            for pill_label, count, bg_hex in pills:
                ui.html(
                    f'<span style="display:inline-block;padding:2px 8px;'
                    f"border-radius:4px;font-size:0.75rem;font-weight:700;"
                    f'background-color:{bg_hex};color:#ffffff;">'
                    f"{pill_label}: {count}</span>",
                    sanitize=False,
                )
        _render_duration_line("Pending Time", stats.pending_time)
        _render_duration_line("Run Time", stats.run_time)


__all__ = [
    "_compute_jobs_stats",
    "_render_jobs_stats_card",
    "DurationStats",
    "JobsSummaryStats",
]
