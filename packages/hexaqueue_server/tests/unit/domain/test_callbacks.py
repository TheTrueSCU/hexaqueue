"""Unit tests for async GitHub callback domain models."""

from __future__ import annotations

from hexaqueue_server.domain.callbacks import (
    CallbackDeliveryResult,
    CallbackKind,
    CallbackOutboxRecord,
    GitHubCorrelationContext,
)


def test_github_correlation_and_outbox_record_roundtrip() -> None:
    """Verify domain models serialize cleanly and default to CHECK_RUN."""
    corr = GitHubCorrelationContext(
        repository="TheTrueSCU/hexaqueue",
        head_sha="a" * 40,
        gh_run_id="99999",
        pr_number=227,
    )
    assert corr.callback_kind is CallbackKind.CHECK_RUN
    rec = CallbackOutboxRecord(
        idempotency_key="run-1:COMPLETED",
        run_id="run-1",
        correlation=corr,
        terminal_status="COMPLETED",
        summary="All checks passed",
    )
    reloaded = CallbackOutboxRecord.model_validate_json(rec.model_dump_json())
    assert reloaded == rec
    res = CallbackDeliveryResult(delivered=True, status_code=201, external_id="42")
    assert res.delivered is True
