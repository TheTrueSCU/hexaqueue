"""Performance microbenchmarks for server fair-share tree building and ranking.

Notes/Architectural Intent:
    Measures hot-path scheduling latency for ``build_pool_scoped_fairshare_tree``
    and ``rank_pending_jobs_by_fairshare`` under realistic multi-tenant job counts.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from hexaqueue_core.domain.job import JobSpec, JobStatus
from hexaqueue_core.domain.lifecycle import JobState, TerminalOutcome
from hexaqueue_core.domain.resources import ResourceRequirements
from hexaqueue_server.domain.fairshare import (
    build_pool_scoped_fairshare_tree,
    rank_pending_jobs_by_fairshare,
)

if TYPE_CHECKING:
    from pytest_benchmark.fixture import BenchmarkFixture


def _seed_jobs(history: int, pending: int) -> tuple[list[JobSpec], float]:
    now_dt = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    jobs: list[JobSpec] = []
    for i in range(history):
        owner = f"user_{i % 10}"
        team = f"team:t{i % 3}"
        jobs.append(
            JobSpec(
                id=f"hist_{i}",
                run_id="run_bench",
                name="work",
                command="echo ok",
                owner=owner,
                tags=[team],
                resources=ResourceRequirements(cpus=(i % 4) + 1, ram_mb=512),
                status=JobStatus(
                    state=JobState.DONE, outcome=TerminalOutcome.COMPLETED
                ),
                created_at=now_dt - timedelta(seconds=i + 10),
                updated_at=now_dt - timedelta(seconds=i),
            )
        )
    for i in range(pending):
        owner = f"user_{i % 10}"
        team = f"team:t{i % 3}"
        jobs.append(
            JobSpec(
                id=f"pend_{i}",
                run_id="run_bench",
                name="work",
                command="echo ok",
                owner=owner,
                priority=i % 5,
                tags=[team],
                resources=ResourceRequirements(cpus=2, ram_mb=512),
                status=JobStatus(state=JobState.PENDING),
                created_at=now_dt - timedelta(seconds=i),
                updated_at=now_dt,
            )
        )
    return jobs, now_dt.timestamp()


def test_perf_build_fairshare_tree_200_jobs(benchmark: BenchmarkFixture) -> None:
    """Benchmark building a pool-scoped FairShareTree across 200 jobs."""
    jobs, now_ts = _seed_jobs(history=200, pending=0)
    tree = benchmark(build_pool_scoped_fairshare_tree, jobs, now=now_ts)
    assert tree.get_node("default") is not None


def test_perf_rank_pending_jobs_100_of_300(benchmark: BenchmarkFixture) -> None:
    """Benchmark ranking 100 pending jobs against 200 historical usage records."""
    jobs, now_ts = _seed_jobs(history=200, pending=100)
    ranked = benchmark(rank_pending_jobs_by_fairshare, jobs, now=now_ts)
    assert len(ranked) == 100


def test_perf_rank_pending_jobs_500_of_1500(benchmark: BenchmarkFixture) -> None:
    """Benchmark ranking 500 pending jobs against 1,000 historical usage records.

    Args:
        benchmark: ``pytest-benchmark`` fixture.

    Returns:
        None.

    Notes/Architectural Intent:
        Tracks higher-scale scheduling latency in ``benchmark_scheduled.yml`` to
        catch super-linear regressions before they impact live queue throughput.
    """
    jobs, now_ts = _seed_jobs(history=1000, pending=500)
    ranked = benchmark(rank_pending_jobs_by_fairshare, jobs, now=now_ts)
    ranked_count = len(ranked)
    assert ranked_count == 500
