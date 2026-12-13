"""Unit tests for pure job and worker flow metrics domain logic."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hexaqueue_core.domain.flow_metrics import (
    FlowMetricsWindow,
    build_flow_metrics_report,
    compute_active_jobs_series,
    compute_latency_stats,
    compute_terminal_breakdown,
    compute_worker_lifetimes,
    extract_job_durations,
)
from hexaqueue_core.domain.job import JobLifecycleEvent, JobSpec
from hexaqueue_core.domain.lifecycle import JobState, JobStatus, TerminalOutcome


def _make_job(
    job_id: str,
    *,
    state: JobState = JobState.DONE,
    outcome: TerminalOutcome | None = TerminalOutcome.COMPLETED,
    created_at: datetime,
    running_at: datetime | None = None,
    completed_at: datetime | None = None,
    updated_at: datetime | None = None,
    worker_id: str | None = None,
    user: str = "alice",
    events: list[JobLifecycleEvent] | None = None,
) -> JobSpec:
    resolved_updated = updated_at or completed_at or running_at or created_at
    return JobSpec(
        id=job_id,
        run_id="run-1",
        name=job_id,
        command="echo ok",
        user=user,
        owner=user,
        assigned_worker_id=worker_id,
        status=JobStatus(
            state=state, outcome=outcome if state == JobState.DONE else None
        ),
        created_at=created_at,
        running_at=running_at,
        completed_at=completed_at,
        updated_at=resolved_updated,
        lifecycle_events=events or [],
    )


def test_compute_latency_stats_empty_single_and_skewed() -> None:
    """Verify quantile calculation for empty, single, negative-clamped, and skewed data."""
    empty = compute_latency_stats([])
    assert empty.count == 0
    assert empty.mean_s == 0.0
    assert empty.p99_s == 0.0

    single = compute_latency_stats([12.5])
    assert single.count == 1
    assert single.min_s == 12.5
    assert single.p50_s == 12.5
    assert single.p95_s == 12.5
    assert single.p99_s == 12.5
    assert single.max_s == 12.5

    skewed = compute_latency_stats([-5.0, 1.0, 2.0, 3.0, 100.0])
    assert skewed.count == 5
    assert skewed.min_s == 0.0
    assert skewed.p50_s == 2.0
    assert skewed.max_s == 100.0
    assert skewed.p95_s > skewed.p50_s
    assert skewed.p99_s > skewed.p95_s


def test_extract_job_durations_from_fields_and_events() -> None:
    """Verify pending and running durations prefer explicit events/timestamps."""
    base = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    job = _make_job(
        "job-events",
        created_at=base,
        updated_at=base + timedelta(seconds=120),
        events=[
            JobLifecycleEvent(
                state=JobState.PENDING, timestamp=base + timedelta(seconds=10)
            ),
            JobLifecycleEvent(
                state=JobState.RUNNING, timestamp=base + timedelta(seconds=40)
            ),
            JobLifecycleEvent(
                state=JobState.DONE,
                outcome=TerminalOutcome.COMPLETED,
                timestamp=base + timedelta(seconds=100),
            ),
        ],
    )
    pending_s, running_s = extract_job_durations(job)
    assert pending_s == 30.0
    assert running_s == 60.0

    pending_only = _make_job(
        "job-pending",
        state=JobState.PENDING,
        outcome=None,
        created_at=base,
    )
    p_s, r_s = extract_job_durations(pending_only)
    assert p_s is None
    assert r_s is None


def test_compute_terminal_breakdown_counts_and_rates() -> None:
    """Verify terminal breakdown counts and proportional shares sum to 1.0."""
    base = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    empty = compute_terminal_breakdown([])
    assert empty.total == 0
    assert empty.rates["COMPLETED"] == 0.0

    jobs = [
        _make_job("j1", outcome=TerminalOutcome.COMPLETED, created_at=base),
        _make_job("j2", outcome=TerminalOutcome.COMPLETED, created_at=base),
        _make_job("j3", outcome=TerminalOutcome.FAILED, created_at=base),
        _make_job("j4", outcome=TerminalOutcome.TIMED_OUT, created_at=base),
        _make_job("j5", state=JobState.RUNNING, outcome=None, created_at=base),
    ]
    breakdown = compute_terminal_breakdown(jobs)
    assert breakdown.total == 4
    assert breakdown.completed == 2
    assert breakdown.failed == 1
    assert breakdown.timed_out == 1
    assert breakdown.cancelled == 0
    assert breakdown.preempted == 0
    assert breakdown.rates["COMPLETED"] == 0.5
    assert breakdown.rates["FAILED"] == 0.25


def test_compute_active_jobs_series_and_worker_lifetimes() -> None:
    """Verify active-job buckets and merged overlapping worker execution intervals."""
    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    t_minus_45m = now - timedelta(minutes=45)
    t_minus_30m = now - timedelta(minutes=30)
    t_minus_15m = now - timedelta(minutes=15)

    j1 = _make_job(
        "j1",
        state=JobState.DONE,
        outcome=TerminalOutcome.COMPLETED,
        created_at=t_minus_45m,
        running_at=t_minus_30m,
        completed_at=t_minus_15m,
        worker_id="w-1",
    )
    # Overlaps j1 on w-1 for 15 minutes; merged busy time must be 25m, not 30m.
    j2 = _make_job(
        "j2",
        state=JobState.DONE,
        outcome=TerminalOutcome.COMPLETED,
        created_at=t_minus_30m,
        running_at=t_minus_30m + timedelta(minutes=5),
        completed_at=t_minus_15m + timedelta(minutes=10),
        worker_id="w-1",
    )

    series = compute_active_jobs_series(
        [j1, j2], window=FlowMetricsWindow.ONE_HOUR, now=now
    )
    assert len(series) == 12
    assert any(point.pending >= 1 for point in series)
    assert any(point.running >= 1 for point in series)

    workers = compute_worker_lifetimes(
        [j1, j2],
        now=now,
        worker_registrations={
            "w-1": (t_minus_45m, now),
        },
    )
    assert len(workers) == 1
    w1 = workers[0]
    assert w1.worker_id == "w-1"
    assert w1.jobs_executed == 2
    assert w1.lifetime_s == 2700.0
    assert w1.busy_s == 1500.0
    assert w1.idle_s == 1200.0
    assert 0.0 <= w1.idle_pct <= 100.0


def test_build_flow_metrics_report_scope_and_window_filtering() -> None:
    """Verify report honors window cutoff and include_workers flag."""
    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    old_job = _make_job(
        "old",
        created_at=now - timedelta(days=10),
        running_at=now - timedelta(days=10) + timedelta(seconds=5),
        completed_at=now - timedelta(days=10) + timedelta(seconds=20),
        worker_id="w-old",
    )
    recent_job = _make_job(
        "recent",
        created_at=now - timedelta(minutes=20),
        running_at=now - timedelta(minutes=15),
        completed_at=now - timedelta(minutes=10),
        worker_id="w-new",
    )

    report = build_flow_metrics_report(
        [old_job, recent_job],
        window=FlowMetricsWindow.ONE_HOUR,
        now=now,
        scope="user",
        include_workers=False,
    )
    assert report.scope == "user"
    assert report.terminal.total == 1
    assert report.pending_latency.count == 1
    assert report.running_latency.count == 1
    assert report.workers == []
