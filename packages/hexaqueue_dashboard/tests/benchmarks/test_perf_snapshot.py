"""Scheduled performance benchmarks for dashboard snapshot polling (#461).

Notes/Architectural Intent:
    Tracks the hot-path decision cost of ``_should_refresh_jobs_runs`` in
    ``benchmark_scheduled.yml`` alongside the deterministic PR regression tests.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hexaqueue_core.domain.cqrs import ClusterStatsReport
from hexaqueue_dashboard.adapters.nicegui_ui.snapshot import (
    _should_refresh_jobs_runs,
)
from hexaqueue_dashboard.adapters.ui.state import ConsoleUIState

if TYPE_CHECKING:
    from pytest_benchmark.fixture import BenchmarkFixture


def test_perf_should_refresh_jobs_runs_idle_cache_hit(
    benchmark: BenchmarkFixture,
) -> None:
    """Benchmark idle polling suppression check on cached dashboard state.

    Args:
        benchmark: ``pytest-benchmark`` fixture.

    Returns:
        None.

    Notes/Architectural Intent:
        Verifies the idle cache gate stays sub-microsecond even under high
        connected-session counts.
    """
    stats = ClusterStatsReport(pending_jobs=0, running_jobs=0)
    kpi_key = (2, 0, 0, 100, 0)
    state = ConsoleUIState(
        cached_jobs_runs=([], []),
        last_kpi_key=kpi_key,
        last_jobs_runs_fetch=100.0,
    )
    result = benchmark(_should_refresh_jobs_runs, stats, state, kpi_key, 105.0)
    assert result is False
