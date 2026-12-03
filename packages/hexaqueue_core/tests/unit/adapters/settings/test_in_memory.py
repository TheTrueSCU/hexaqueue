"""Unit tests for InMemoryClusterSettingsAdapter."""

from __future__ import annotations

import pytest

from hexaqueue_core.adapters.settings.in_memory import InMemoryClusterSettingsAdapter
from hexaqueue_core.domain.settings import ClusterSettingRecord


@pytest.mark.asyncio
async def test_in_memory_adapter_crud_roundtrip() -> None:
    """Verify get, put, list, and delete operations on InMemoryClusterSettingsAdapter."""
    adapter = InMemoryClusterSettingsAdapter()
    empty = await adapter.list_records()
    assert empty == []
    missing = await adapter.get_record("budget")
    assert missing is None

    rec_b = ClusterSettingRecord(
        namespace="intake", values={"accepting_jobs": False}, config_hash="h2"
    )
    rec_a = ClusterSettingRecord(
        namespace="budget", values={"daily_cap_usd": 5.0}, config_hash="h1"
    )
    await adapter.put_record(rec_b)
    await adapter.put_record(rec_a)

    listed = await adapter.list_records()
    assert [r.namespace for r in listed] == ["budget", "intake"]

    fetched = await adapter.get_record("budget")
    assert fetched is not None
    assert fetched.values["daily_cap_usd"] == 5.0

    deleted = await adapter.delete_record("budget")
    assert deleted is True
    deleted_again = await adapter.delete_record("budget")
    assert deleted_again is False
