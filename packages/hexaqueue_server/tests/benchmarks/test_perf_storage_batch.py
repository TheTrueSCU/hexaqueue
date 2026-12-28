"""Scheduled performance benchmarks for batched storage persistence (#459).

Notes/Architectural Intent:
    Measures ``OciAutonomousDatabaseStorageAdapter._sync_persist_batch`` latency
    on a mixed run/job/node batch against in-memory SQLite so regressions in
    batch prefetching or ``no_autoflush`` behavior surface in
    ``benchmark_scheduled.yml`` trend reports.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import RunState
from hexaqueue_core.domain.node import ComputeNodeProfile, NodeProvisioningTier
from hexaqueue_server.adapters.storage.oracle import (
    OciAutonomousDatabaseStorageAdapter,
)
from hexaqueue_server.domain.models import RunStatusReport

if TYPE_CHECKING:
    from pytest_benchmark.fixture import BenchmarkFixture


def _build_mixed_batch() -> list[tuple[str, Any]]:
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    runs = [
        RunStatusReport(
            id=f"bench-run-{i}",
            run_id=f"bench-run-{i}",
            status="RUNNING",
            state=RunState.RUNNING,
            total_jobs=25,
            completed_jobs=0,
            failed_jobs=0,
            pending_jobs=25,
            running_jobs=0,
            created_at=now,
            updated_at=now,
        )
        for i in range(2)
    ]
    jobs = [
        JobSpec(
            id=f"bench-job-{i}",
            run_id=f"bench-run-{i % 2}",
            name=f"work-{i}",
            command="echo ok",
        )
        for i in range(50)
    ]
    nodes = [
        ComputeNodeProfile(
            node_id=f"bench-node-{i}",
            tier=NodeProvisioningTier.STATIC,
        )
        for i in range(4)
    ]
    return (
        [("run", r) for r in runs]
        + [("job", j) for j in jobs]
        + [("node", n) for n in nodes]
    )


def test_perf_sync_persist_batch_56_entities(benchmark: BenchmarkFixture) -> None:
    """Benchmark updating a 56-entity mixed batch via _sync_persist_batch.

    Args:
        benchmark: ``pytest-benchmark`` fixture.

    Returns:
        None.

    Notes/Architectural Intent:
        Pre-seeds the schema and initial rows so the benchmark measures steady-state
        prefetch + upsert batch cost rather than DDL creation.
    """
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )
    adapter = OciAutonomousDatabaseStorageAdapter(
        engine=engine,
        flush_interval_seconds=60.0,
    )
    asyncio.run(adapter._ensure_schema())
    batch = _build_mixed_batch()
    adapter._sync_persist_batch(batch)
    try:
        benchmark(adapter._sync_persist_batch, batch)
    finally:
        engine.dispose()
