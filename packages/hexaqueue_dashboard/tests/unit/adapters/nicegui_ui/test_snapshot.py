"""Unit tests for nicegui_ui snapshot helpers."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any, cast

import pytest
from hexastack_auth.domain.models import Identity

if TYPE_CHECKING:
    from hexastack_cqrs.infra.pipeline import ExecutionPipeline

from hexaqueue_core.domain.cqrs import ClusterStatsReport
from hexaqueue_dashboard.adapters.nicegui_ui.snapshot import (
    _IDLE_JOBS_REFRESH_SECONDS,
    _dispatch_query_offloop,
    _resolve_is_admin_view,
    _should_refresh_jobs_runs,
)
from hexaqueue_dashboard.adapters.ui.state import ConsoleUIState


def test_resolve_is_admin_view_non_admin_identity() -> None:
    """Verify _resolve_is_admin_view returns False when identity lacks admin role."""
    ident = Identity(user_id="u1", roles=frozenset({"user"}))
    is_admin = _resolve_is_admin_view(ident, "admin")
    assert is_admin is False


@pytest.mark.anyio
async def test_dispatch_query_offloop_keeps_event_loop_responsive() -> None:
    """Verify synchronous CQRS queries run off the asyncio event loop.

    Returns:
        None.

    Notes/Architectural Intent:
        Regression guard for #461: ensures slow synchronous HTTP calls inside
        ``pipeline.execute`` cannot stall NiceGUI websocket heartbeats.
    """

    class _BlockingPipeline:
        def execute(self, query: Any) -> str:
            time.sleep(0.08)
            return f"ok:{query}"

    ticks = 0
    stop = asyncio.Event()

    async def _ticker() -> None:
        nonlocal ticks
        while not stop.is_set():
            ticks += 1
            await asyncio.sleep(0.01)

    ticker_task = asyncio.create_task(_ticker())
    try:
        pipeline = cast("ExecutionPipeline", _BlockingPipeline())
        result = await _dispatch_query_offloop(pipeline, "stats")
    finally:
        stop.set()
        await ticker_task

    assert result == "ok:stats"
    tick_progressed = ticks >= 3
    assert tick_progressed is True


def test_should_refresh_jobs_runs_bounds_idle_polling() -> None:
    """Verify idle dashboard polling skips redundant fetches until KPI or TTL changes.

    Returns:
        None.

    Notes/Architectural Intent:
        Regression guard for #461: suppresses unnecessary ``/v1/jobs`` and
        ``/v1/runs`` traffic while the cluster is idle.
    """
    idle_stats = ClusterStatsReport(pending_jobs=0, running_jobs=0)
    active_stats = ClusterStatsReport(pending_jobs=1, running_jobs=0)
    kpi_key = (1, 0, 0, 10, 0)
    changed_kpi = (1, 0, 0, 11, 0)

    state = ConsoleUIState(
        cached_jobs_runs=([], []),
        last_kpi_key=kpi_key,
        last_jobs_runs_fetch=100.0,
    )

    skip_idle = _should_refresh_jobs_runs(idle_stats, state, kpi_key, now=105.0)
    assert skip_idle is False

    refresh_ttl = _should_refresh_jobs_runs(
        idle_stats, state, kpi_key, now=100.0 + _IDLE_JOBS_REFRESH_SECONDS
    )
    assert refresh_ttl is True

    refresh_active = _should_refresh_jobs_runs(active_stats, state, kpi_key, now=101.0)
    assert refresh_active is True

    refresh_kpi = _should_refresh_jobs_runs(idle_stats, state, changed_kpi, now=101.0)
    assert refresh_kpi is True

    refresh_cold = _should_refresh_jobs_runs(idle_stats, None, kpi_key, now=101.0)
    assert refresh_cold is True
