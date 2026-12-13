"""Pure domain models and aggregation logic for job and worker flow metrics.

Notes/Architectural Intent:
    Provides cloud-agnostic, immutable telemetry projections over ``JobSpec``
    lifecycle timestamps and ``JobLifecycleEvent`` histories (ADR-001 / ADR-003).
    All calculations are deterministic, side-effect-free, and safe against empty,
    single-sample, or skewed distributions.
"""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState, TerminalOutcome


class FlowMetricsWindow(StrEnum):
    """Supported aggregation time windows for flow metrics reports."""

    ONE_HOUR = "1h"
    TWENTY_FOUR_HOURS = "24h"
    SEVEN_DAYS = "7d"
    THIRTY_DAYS = "30d"

    @property
    def duration_seconds(self) -> int:
        """Return total window duration in seconds."""
        return {
            FlowMetricsWindow.ONE_HOUR: 3600,
            FlowMetricsWindow.TWENTY_FOUR_HOURS: 86400,
            FlowMetricsWindow.SEVEN_DAYS: 7 * 86400,
            FlowMetricsWindow.THIRTY_DAYS: 30 * 86400,
        }[self]

    @property
    def bucket_seconds(self) -> int:
        """Return bucket width in seconds for active-job time-series charts."""
        return {
            FlowMetricsWindow.ONE_HOUR: 300,
            FlowMetricsWindow.TWENTY_FOUR_HOURS: 3600,
            FlowMetricsWindow.SEVEN_DAYS: 6 * 3600,
            FlowMetricsWindow.THIRTY_DAYS: 86400,
        }[self]


class LatencyStats(BaseModel):
    """Immutable latency distribution summary in seconds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    count: int = Field(default=0, ge=0, description="Number of observed samples")
    max_s: float = Field(default=0.0, ge=0.0, description="Maximum duration in seconds")
    mean_s: float = Field(default=0.0, ge=0.0, description="Mean duration in seconds")
    min_s: float = Field(default=0.0, ge=0.0, description="Minimum duration in seconds")
    p50_s: float = Field(default=0.0, ge=0.0, description="Median (p50) in seconds")
    p95_s: float = Field(default=0.0, ge=0.0, description="95th percentile in seconds")
    p99_s: float = Field(default=0.0, ge=0.0, description="99th percentile in seconds")


class ActiveJobsPoint(BaseModel):
    """Point-in-time count of non-terminal jobs grouped by lifecycle state."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    blocked: int = Field(default=0, ge=0)
    bucket_start: datetime = Field(description="UTC timestamp of the sample bucket")
    cleanup: int = Field(default=0, ge=0)
    pending: int = Field(default=0, ge=0)
    provisioning: int = Field(default=0, ge=0)
    running: int = Field(default=0, ge=0)


class TerminalBreakdown(BaseModel):
    """Counts and proportional rates of terminal job outcomes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cancelled: int = Field(default=0, ge=0)
    completed: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    preempted: int = Field(default=0, ge=0)
    rates: dict[str, float] = Field(
        default_factory=dict,
        description="Per-outcome share of total terminal jobs in [0.0, 1.0]",
    )
    timed_out: int = Field(default=0, ge=0)
    total: int = Field(default=0, ge=0)


class WorkerLifetimeStats(BaseModel):
    """Lifecycle and utilization summary for a single worker/runner."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    busy_s: float = Field(default=0.0, ge=0.0)
    idle_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    idle_s: float = Field(default=0.0, ge=0.0)
    jobs_executed: int = Field(default=0, ge=0)
    lifetime_s: float = Field(default=0.0, ge=0.0)
    registered_at: datetime = Field(description="UTC registration or first-seen time")
    terminated_at: datetime | None = Field(
        default=None, description="UTC termination time if terminated, else None"
    )
    worker_id: str = Field(description="Worker identifier")


class FlowMetricsReport(BaseModel):
    """Aggregated flow-metrics payload returned by `/v1/metrics/flow`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    active_series: list[ActiveJobsPoint] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    pending_latency: LatencyStats = Field(default_factory=LatencyStats)
    running_latency: LatencyStats = Field(default_factory=LatencyStats)
    scope: str = Field(default="cluster", description="'cluster' or 'user'")
    terminal: TerminalBreakdown = Field(default_factory=TerminalBreakdown)
    window: FlowMetricsWindow = Field(default=FlowMetricsWindow.TWENTY_FOUR_HOURS)
    workers: list[WorkerLifetimeStats] = Field(default_factory=list)


def _ensure_utc(ts: datetime) -> datetime:
    """Normalize naive datetimes to UTC."""
    if ts.tzinfo is None:
        return ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def _quantile(sorted_values: Sequence[float], q: float) -> float:
    """Compute linear-interpolated quantile ``q`` in ``[0, 1]`` for non-empty sorted values."""
    n = len(sorted_values)
    if n == 1:
        return sorted_values[0]
    pos = q * (n - 1)
    lo = int(pos)
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * frac


def compute_latency_stats(durations_s: Sequence[float]) -> LatencyStats:
    """Compute summary latency distribution statistics in seconds.

    Args:
        durations_s: Iterable of durations in seconds. Negative values are
            clamped to ``0.0`` to guard against clock skew.

    Returns:
        Immutable ``LatencyStats`` with min, mean, p50, p95, p99, and max.

    Raises:
        None.

    Notes/Architectural Intent:
        Uses linear interpolation (NumPy default method) over sorted samples
        with zero third-party numeric dependencies inside ``hexaqueue_core``.
    """
    if not durations_s:
        return LatencyStats()
    cleaned = sorted(max(0.0, float(v)) for v in durations_s)
    count = len(cleaned)
    mean_val = sum(cleaned) / count
    return LatencyStats(
        count=count,
        min_s=round(cleaned[0], 4),
        mean_s=round(mean_val, 4),
        p50_s=round(_quantile(cleaned, 0.50), 4),
        p95_s=round(_quantile(cleaned, 0.95), 4),
        p99_s=round(_quantile(cleaned, 0.99), 4),
        max_s=round(cleaned[-1], 4),
    )


def _first_event_timestamp(job: JobSpec, state: JobState) -> datetime | None:
    """Return the earliest lifecycle event timestamp matching ``state``."""
    matches = [ev.timestamp for ev in job.lifecycle_events if ev.state == state]
    return _ensure_utc(min(matches)) if matches else None


def extract_job_durations(job: JobSpec) -> tuple[float | None, float | None]:
    """Extract ``(pending_s, running_s)`` durations for a single job.

    Args:
        job: ``JobSpec`` entity containing lifecycle timestamps and/or events.

    Returns:
        Tuple of ``(pending_seconds, running_seconds)`` where either value may
        be ``None`` if the job has not yet transitioned past that phase.

    Raises:
        None.

    Notes/Architectural Intent:
        Reuses existing ``JobSpec.created_at``, ``running_at``, ``completed_at``,
        and ``lifecycle_events`` so legacy records remain reportable without a
        breaking schema migration.
    """
    queued_at = _first_event_timestamp(job, JobState.PENDING) or _ensure_utc(
        job.created_at
    )
    started_at = (
        _ensure_utc(job.running_at)
        if job.running_at is not None
        else _first_event_timestamp(job, JobState.RUNNING)
    )
    finished_at = (
        _ensure_utc(job.completed_at)
        if job.completed_at is not None
        else _first_event_timestamp(job, JobState.DONE)
    )
    if finished_at is None and job.status.state == JobState.DONE:
        finished_at = _ensure_utc(job.updated_at)

    pending_s: float | None = None
    if started_at is not None:
        pending_s = max(0.0, (started_at - queued_at).total_seconds())

    running_s: float | None = None
    if started_at is not None and finished_at is not None:
        running_s = max(0.0, (finished_at - started_at).total_seconds())

    return pending_s, running_s


def compute_terminal_breakdown(jobs: Sequence[JobSpec]) -> TerminalBreakdown:
    """Aggregate terminal outcome counts and rates across ``jobs``.

    Args:
        jobs: Collection of ``JobSpec`` entities to analyze.

    Returns:
        ``TerminalBreakdown`` containing counts and fractional shares in ``[0.0, 1.0]``.

    Raises:
        None.
    """
    counts: dict[TerminalOutcome, int] = dict.fromkeys(TerminalOutcome, 0)
    for job in jobs:
        if job.status.state == JobState.DONE and job.status.outcome is not None:
            counts[job.status.outcome] += 1
    total = sum(counts.values())
    rates = {
        outcome.value: round(count / total, 4) if total > 0 else 0.0
        for outcome, count in counts.items()
    }
    return TerminalBreakdown(
        completed=counts[TerminalOutcome.COMPLETED],
        failed=counts[TerminalOutcome.FAILED],
        cancelled=counts[TerminalOutcome.CANCELLED],
        timed_out=counts[TerminalOutcome.TIMED_OUT],
        preempted=counts[TerminalOutcome.PREEMPTED],
        total=total,
        rates=rates,
    )


def _state_at_timestamp(job: JobSpec, sample_ts: datetime) -> JobState | None:
    """Determine a job's ``JobState`` at ``sample_ts`` from events or coarse timestamps."""
    created_at = _ensure_utc(job.created_at)
    if sample_ts < created_at:
        return None
    if job.lifecycle_events:
        ordered = sorted(job.lifecycle_events, key=lambda ev: _ensure_utc(ev.timestamp))
        current: JobState | None = None
        for ev in ordered:
            if _ensure_utc(ev.timestamp) <= sample_ts:
                current = ev.state
            else:
                break
        if current is not None:
            return current
    completed_at = (
        _ensure_utc(job.completed_at) if job.completed_at is not None else None
    )
    if completed_at is not None and sample_ts >= completed_at:
        return JobState.DONE
    running_at = _ensure_utc(job.running_at) if job.running_at is not None else None
    if running_at is not None and sample_ts >= running_at:
        return JobState.RUNNING
    if job.status.state == JobState.DONE and sample_ts >= _ensure_utc(job.updated_at):
        return JobState.DONE
    return JobState.PENDING if job.status.state == JobState.DONE else job.status.state


def compute_active_jobs_series(
    jobs: Sequence[JobSpec],
    *,
    window: FlowMetricsWindow,
    now: datetime,
) -> list[ActiveJobsPoint]:
    """Build a time-series of active (non-terminal) job counts over ``window``.

    Args:
        jobs: Jobs to project across sample buckets.
        window: Selected aggregation window.
        now: Reference UTC end timestamp for the series.

    Returns:
        Ordered list of ``ActiveJobsPoint`` entries spanning ``[now - window, now]``.

    Raises:
        None.
    """
    ref_now = _ensure_utc(now)
    bucket_s = window.bucket_seconds
    num_buckets = max(1, window.duration_seconds // bucket_s)
    start_ts = ref_now - timedelta(seconds=num_buckets * bucket_s)

    series: list[ActiveJobsPoint] = []
    for i in range(1, num_buckets + 1):
        bucket_ts = start_ts + timedelta(seconds=i * bucket_s)
        pending = running = blocked = provisioning = cleanup = 0
        for job in jobs:
            state = _state_at_timestamp(job, bucket_ts)
            if state == JobState.PENDING:
                pending += 1
            elif state == JobState.RUNNING:
                running += 1
            elif state == JobState.BLOCKED:
                blocked += 1
            elif state == JobState.PROVISIONING:
                provisioning += 1
            elif state == JobState.CLEANUP:
                cleanup += 1
        series.append(
            ActiveJobsPoint(
                bucket_start=bucket_ts,
                pending=pending,
                running=running,
                blocked=blocked,
                provisioning=provisioning,
                cleanup=cleanup,
            )
        )
    return series


def _merge_intervals(
    intervals: Sequence[tuple[datetime, datetime]],
) -> float:
    """Return total merged duration in seconds across potentially overlapping intervals."""
    if not intervals:
        return 0.0
    ordered = sorted(intervals, key=lambda pair: pair[0])
    cur_start, cur_end = ordered[0]
    total_s = 0.0
    for start, end in ordered[1:]:
        if start <= cur_end:
            if end > cur_end:
                cur_end = end
        else:
            total_s += max(0.0, (cur_end - cur_start).total_seconds())
            cur_start, cur_end = start, end
    total_s += max(0.0, (cur_end - cur_start).total_seconds())
    return total_s


def _collect_worker_execution_bounds(
    jobs: Sequence[JobSpec],
    ref_now: datetime,
) -> tuple[
    dict[str, list[tuple[datetime, datetime]]],
    dict[str, int],
    dict[str, list[datetime]],
]:
    """Accumulate per-worker execution intervals, counts, and observed timestamps."""
    intervals_by_worker: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    jobs_count: dict[str, int] = defaultdict(int)
    seen_bounds: dict[str, list[datetime]] = defaultdict(list)

    for job in jobs:
        worker_id = job.assigned_worker_id
        if not worker_id:
            continue
        jobs_count[worker_id] += 1
        started_at = (
            _ensure_utc(job.running_at)
            if job.running_at is not None
            else _first_event_timestamp(job, JobState.RUNNING)
        )
        finished_at = (
            _ensure_utc(job.completed_at)
            if job.completed_at is not None
            else _first_event_timestamp(job, JobState.DONE)
        )
        if started_at is not None:
            end_ts = max(
                started_at, finished_at if finished_at is not None else ref_now
            )
            intervals_by_worker[worker_id].append((started_at, end_ts))
            seen_bounds[worker_id].extend([started_at, end_ts])
        else:
            seen_bounds[worker_id].append(_ensure_utc(job.updated_at))

    return intervals_by_worker, jobs_count, seen_bounds


def _resolve_worker_window(
    worker_id: str,
    registrations: Mapping[str, tuple[datetime, datetime | None]],
    seen_bounds: Mapping[str, list[datetime]],
) -> tuple[datetime, datetime | None]:
    """Resolve ``(registered_at, terminated_at)`` for a worker."""
    reg_pair = registrations.get(worker_id)
    if reg_pair is not None:
        terminated_at = _ensure_utc(reg_pair[1]) if reg_pair[1] is not None else None
        return _ensure_utc(reg_pair[0]), terminated_at
    return min(seen_bounds[worker_id]), None


def compute_worker_lifetimes(
    jobs: Sequence[JobSpec],
    *,
    now: datetime,
    worker_registrations: Mapping[str, tuple[datetime, datetime | None]] | None = None,
) -> list[WorkerLifetimeStats]:
    """Compute per-worker lifetime, busy time, idle time, and job counts.

    Args:
        jobs: Jobs containing ``assigned_worker_id`` and execution timestamps.
        now: Reference UTC timestamp for active (non-terminated) workers.
        worker_registrations: Optional mapping of
            ``worker_id -> (registered_at, terminated_at)``.

    Returns:
        Sorted list of ``WorkerLifetimeStats`` ordered by ``worker_id``.

    Raises:
        None.

    Notes/Architectural Intent:
        Merges overlapping execution intervals per worker so concurrent slices
        never produce negative idle time or idle percentages outside ``[0, 100]``.
    """
    ref_now = _ensure_utc(now)
    intervals_by_worker, jobs_count, seen_bounds = _collect_worker_execution_bounds(
        jobs, ref_now
    )
    registrations = worker_registrations or {}
    all_worker_ids = sorted(set(jobs_count.keys()) | set(registrations.keys()))
    results: list[WorkerLifetimeStats] = []
    for worker_id in all_worker_ids:
        registered_at, terminated_at = _resolve_worker_window(
            worker_id, registrations, seen_bounds
        )
        end_bound = terminated_at if terminated_at is not None else ref_now
        lifetime_s = max(0.0, (end_bound - registered_at).total_seconds())
        busy_s = min(lifetime_s, _merge_intervals(intervals_by_worker[worker_id]))
        idle_s = max(0.0, lifetime_s - busy_s)
        idle_pct = round((idle_s / lifetime_s) * 100.0, 2) if lifetime_s > 0 else 0.0
        results.append(
            WorkerLifetimeStats(
                worker_id=worker_id,
                registered_at=registered_at,
                terminated_at=terminated_at,
                lifetime_s=round(lifetime_s, 4),
                busy_s=round(busy_s, 4),
                idle_s=round(idle_s, 4),
                idle_pct=idle_pct,
                jobs_executed=jobs_count[worker_id],
            )
        )
    return results


def build_flow_metrics_report(
    jobs: Sequence[JobSpec],
    *,
    window: FlowMetricsWindow = FlowMetricsWindow.TWENTY_FOUR_HOURS,
    now: datetime | None = None,
    scope: str = "cluster",
    worker_registrations: Mapping[str, tuple[datetime, datetime | None]] | None = None,
    include_workers: bool = True,
) -> FlowMetricsReport:
    """Build a complete ``FlowMetricsReport`` scoped to ``window``.

    Args:
        jobs: Pre-filtered collection of ``JobSpec`` records visible to the caller.
        window: Aggregation window (default ``24h``).
        now: Optional reference UTC timestamp (defaults to ``datetime.now(UTC)``).
        scope: Visibility scope string (``"cluster"`` or ``"user"``).
        worker_registrations: Optional worker lifecycle bounds for idle accounting.
        include_workers: Whether to populate ``workers`` (disabled for non-admin scopes).

    Returns:
        Immutable ``FlowMetricsReport`` ready for API/CLI/dashboard presentation.

    Raises:
        None.
    """
    ref_now = _ensure_utc(now) if now is not None else datetime.now(UTC)
    cutoff = ref_now - timedelta(seconds=window.duration_seconds)
    window_jobs = [
        job
        for job in jobs
        if _ensure_utc(job.updated_at) >= cutoff or job.status.state != JobState.DONE
    ]

    pending_durations: list[float] = []
    running_durations: list[float] = []
    for job in window_jobs:
        pending_s, running_s = extract_job_durations(job)
        if pending_s is not None:
            pending_durations.append(pending_s)
        if running_s is not None:
            running_durations.append(running_s)

    workers = (
        compute_worker_lifetimes(
            window_jobs, now=ref_now, worker_registrations=worker_registrations
        )
        if include_workers
        else []
    )

    return FlowMetricsReport(
        window=window,
        generated_at=ref_now,
        scope=scope,
        active_series=compute_active_jobs_series(
            window_jobs, window=window, now=ref_now
        ),
        pending_latency=compute_latency_stats(pending_durations),
        running_latency=compute_latency_stats(running_durations),
        terminal=compute_terminal_breakdown(window_jobs),
        workers=workers,
    )


__all__ = [
    "ActiveJobsPoint",
    "build_flow_metrics_report",
    "compute_active_jobs_series",
    "compute_latency_stats",
    "compute_terminal_breakdown",
    "compute_worker_lifetimes",
    "extract_job_durations",
    "FlowMetricsReport",
    "FlowMetricsWindow",
    "LatencyStats",
    "TerminalBreakdown",
    "WorkerLifetimeStats",
]
