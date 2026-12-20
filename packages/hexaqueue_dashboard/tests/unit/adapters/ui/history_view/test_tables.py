"""Unit tests for History Explorer filtering and pagination helpers."""

from __future__ import annotations

from datetime import UTC, datetime

from hexaqueue_core.domain.lifecycle import JobState, TerminalOutcome
from hexaqueue_dashboard.adapters.ui.history_view.tables import (
    filter_history_runs,
    paginate_history_items,
)
from hexaqueue_server.domain.models import RunStatusReport


def test_paginate_history_items() -> None:
    """Verify pagination slice, total pages, and clamping."""
    page_items, total_pages, clamped = paginate_history_items(list(range(55)), 2, 25)
    assert len(page_items) == 25
    assert total_pages == 3
    assert clamped == 2


def test_filter_history_runs_by_owner() -> None:
    """Verify filter_history_runs filters exact owner when not ALL."""
    base = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    r_alice = RunStatusReport(
        run_id="r-alice",
        name="Alice Run",
        owner="alice",
        total_jobs=1,
        completed_jobs=1,
        failed_jobs=0,
        running_jobs=0,
        pending_jobs=0,
        state=JobState.DONE,
        outcome=TerminalOutcome.FAILED,
        created_at=base,
        updated_at=base,
    )
    r_bob = RunStatusReport(
        run_id="r-bob",
        name="Bob Run",
        owner="bob",
        total_jobs=1,
        completed_jobs=1,
        failed_jobs=0,
        running_jobs=0,
        pending_jobs=0,
        state=JobState.DONE,
        outcome=TerminalOutcome.FAILED,
        created_at=base,
        updated_at=base,
    )

    filtered = filter_history_runs([r_alice, r_bob], owner_filter="alice")
    assert [r.run_id for r in filtered] == ["r-alice"]

    unfiltered = filter_history_runs([r_alice, r_bob], owner_filter="ALL")
    assert len(unfiltered) == 2
