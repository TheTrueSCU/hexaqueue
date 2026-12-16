"""Unit tests for hexaqueue_core.domain.infra_logs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from hexaqueue_core.domain.infra_logs import (
    InfraLogEntry,
    InfraLogQuery,
    InfraLogQueryResult,
    InfraLogSource,
)


def test_infra_log_query_defaults_and_time_window_validation() -> None:
    """Verify InfraLogQuery defaults and inverted time-window rejection."""
    query = InfraLogQuery()
    assert query.source == InfraLogSource.ALL
    assert query.limit == 100

    now = datetime.now(UTC)
    with pytest.raises(ValidationError):
        InfraLogQuery(since=now, until=now - timedelta(minutes=5))


def test_infra_log_entry_and_result_models() -> None:
    """Verify InfraLogEntry and InfraLogQueryResult serialization."""
    now = datetime.now(UTC)
    entry = InfraLogEntry(
        timestamp=now,
        source=InfraLogSource.WORKER_JOURNAL,
        message="Worker registered",
        node_id="worker-1",
        level="INFO",
    )
    result = InfraLogQueryResult(
        entries=(entry,),
        enabled=True,
        provider="oci",
        status_message="ok",
    )
    dumped = result.model_dump(mode="json")
    assert dumped["enabled"] is True
    assert dumped["provider"] == "oci"
    assert len(dumped["entries"]) == 1
    assert dumped["entries"][0]["node_id"] == "worker-1"
