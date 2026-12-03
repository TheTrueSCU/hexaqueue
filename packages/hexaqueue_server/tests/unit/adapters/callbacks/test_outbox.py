"""Unit tests for ``SqliteCallbackOutboxAdapter``."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hexaqueue_server.adapters.callbacks.outbox import SqliteCallbackOutboxAdapter
from hexaqueue_server.domain.callbacks import (
    CallbackOutboxRecord,
    GitHubCorrelationContext,
)


@pytest.mark.asyncio
async def test_sqlite_outbox_persists_across_reopen_and_dedups_pr_shas(
    tmp_path: Path,
) -> None:
    """Verify SQLite outbox survives restart, enforces idempotency, and finds superseded PR runs."""
    db_file = tmp_path / "callbacks.db"
    now = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)

    outbox1 = SqliteCallbackOutboxAdapter(db_file)
    corr_old = GitHubCorrelationContext(
        repository="TheTrueSCU/hexaqueue",
        head_sha="1" * 40,
        gh_run_id="100",
        pr_number=227,
    )
    await outbox1.register_correlation("run-old", corr_old)

    superseded = await outbox1.find_superseded_runs(
        "TheTrueSCU/hexaqueue", 227, "2" * 40
    )
    assert superseded == ["run-old"]
    await outbox1.mark_run_superseded("run-old")
    superseded_after = await outbox1.find_superseded_runs(
        "TheTrueSCU/hexaqueue", 227, "2" * 40
    )
    assert superseded_after == []

    rec = CallbackOutboxRecord(
        idempotency_key="run-old:COMPLETED",
        run_id="run-old",
        correlation=corr_old,
        terminal_status="COMPLETED",
        next_retry_at=now,
    )
    first = await outbox1.enqueue_callback(rec)
    dup = await outbox1.enqueue_callback(rec.model_copy(update={"summary": "changed"}))
    assert first.idempotency_key == dup.idempotency_key
    assert dup.summary == ""
    outbox1.close()

    # Reopen from disk to verify restart durability
    outbox2 = SqliteCallbackOutboxAdapter(db_file)
    pending = await outbox2.list_pending(now=now)
    assert len(pending) == 1
    assert pending[0].run_id == "run-old"

    await outbox2.mark_retry_failed(
        "run-old:COMPLETED",
        attempts=1,
        next_retry_at=now + timedelta(seconds=10),
        last_error="HTTP 502",
    )
    assert await outbox2.list_pending(now=now + timedelta(seconds=5)) == []
    assert len(await outbox2.list_pending(now=now + timedelta(seconds=15))) == 1

    await outbox2.mark_delivered(
        "run-old:COMPLETED", delivered_at=now + timedelta(seconds=16)
    )
    assert await outbox2.list_pending(now=now + timedelta(seconds=30)) == []
    outbox2.close()
