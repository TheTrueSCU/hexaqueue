"""Unit tests for pool-scoped fair-share accounting and dispatch ranking."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hexaqueue_core.domain.job import JobSpec, JobStatus
from hexaqueue_core.domain.lifecycle import JobState, TerminalOutcome
from hexaqueue_core.domain.resources import ResourceRequirements
from hexaqueue_server.domain.fairshare import (
    build_pool_scoped_fairshare_tree,
    rank_pending_jobs_by_fairshare,
)


def _make_job(
    job_id: str,
    owner: str,
    *,
    state: JobState = JobState.PENDING,
    priority: int = 0,
    cpus: int = 1,
    tags: list[str] | None = None,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
    name: str = "task",
) -> JobSpec:
    ts = created_at or datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    return JobSpec(
        id=job_id,
        run_id="run_test",
        name=name,
        command="echo ok",
        owner=owner,
        priority=priority,
        tags=tags or [],
        resources=ResourceRequirements(cpus=cpus, ram_mb=512),
        status=JobStatus(
            state=state,
            outcome=TerminalOutcome.COMPLETED if state == JobState.DONE else None,
        ),
        created_at=ts,
        updated_at=updated_at or ts,
    )


def test_rank_prefers_idle_user_over_heavy_user() -> None:
    """At equal static priority, an idle user's pending job is leased before a heavy user's."""
    now_dt = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    now_ts = now_dt.timestamp()
    jobs = [
        *[
            _make_job(
                f"heavy_done_{i}",
                "alice",
                state=JobState.DONE,
                cpus=16,
                updated_at=now_dt - timedelta(seconds=10),
            )
            for i in range(5)
        ],
        _make_job(
            "alice_pending",
            "alice",
            created_at=now_dt - timedelta(seconds=5),
        ),
        _make_job(
            "bob_pending",
            "bob",
            created_at=now_dt - timedelta(seconds=1),
        ),
    ]
    ranked = rank_pending_jobs_by_fairshare(jobs, now=now_ts)
    assert [j.id for j in ranked] == ["bob_pending", "alice_pending"]


def test_personal_tier_incurs_zero_fairshare_cost() -> None:
    """PERSONAL-tier jobs do not penalize the owner's SHARED fair-share factor."""
    now_dt = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    now_ts = now_dt.timestamp()
    jobs = [
        _make_job(
            "personal_heavy",
            "alice",
            state=JobState.DONE,
            cpus=64,
            tags=["trust_tier:PERSONAL"],
            updated_at=now_dt,
        ),
    ]
    tree = build_pool_scoped_fairshare_tree(jobs, now=now_ts)
    assert tree.get_node("alice") is None


def test_team_scope_isolation_and_task_filter() -> None:
    """TEAM jobs nest under team:<id> and task_names filters eligible candidates."""
    now_dt = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    now_ts = now_dt.timestamp()
    jobs = [
        _make_job(
            "ml_done",
            "alice",
            state=JobState.DONE,
            cpus=32,
            tags=["team:ml"],
            updated_at=now_dt,
        ),
        _make_job("ml_pending", "alice", name="train", tags=["team:ml"]),
        _make_job("other_pending", "bob", name="eval", tags=["team:platform"]),
    ]
    tree = build_pool_scoped_fairshare_tree(jobs, now=now_ts)
    assert tree.get_node("team:ml") is not None
    assert tree.get_node("team:ml:alice") is not None

    filtered = rank_pending_jobs_by_fairshare(jobs, now=now_ts, task_names=["eval"])
    assert [j.id for j in filtered] == ["other_pending"]

    empty = rank_pending_jobs_by_fairshare(jobs, now=now_ts, task_names=["missing"])
    assert empty == []


def test_decay_restores_heavy_user_fairshare_factor() -> None:
    """Decayed historical usage restores a heavy user's factor relative to fresh usage."""
    t0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    later_dt = t0 + timedelta(days=3)
    jobs_at_t0 = [
        _make_job("alice_old", "alice", state=JobState.DONE, cpus=32, updated_at=t0),
    ]
    jobs_later = [
        *jobs_at_t0,
        _make_job("bob_new", "bob", state=JobState.DONE, cpus=32, updated_at=later_dt),
    ]
    tree_fresh = build_pool_scoped_fairshare_tree(jobs_at_t0, now=t0.timestamp())
    factor_fresh = tree_fresh.compute_fairshare_factor("alice", t0.timestamp())

    later = later_dt.timestamp()
    tree_later = build_pool_scoped_fairshare_tree(jobs_later, now=later)
    factor_later = tree_later.compute_fairshare_factor("alice", later)
    assert factor_later > factor_fresh
