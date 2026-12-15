"""Unit tests for hexaqueue_server.adapters.cloud.oci_logs."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from hexaqueue_core.domain.infra_logs import InfraLogQuery, InfraLogSource
from hexaqueue_server.adapters.cloud.oci_logs import (
    NoOpInfraLogQueryAdapter,
    OciInfraLogQueryAdapter,
)


class _FakeOciSearchClient:
    """In-memory stub for oci.loggingsearch.LogSearchClient."""

    def __init__(self, results: list[Any]) -> None:
        self.calls: list[dict[str, Any]] = []
        self._results = results

    def search_logs(self, *, search_logs_details: Any, limit: int) -> SimpleNamespace:
        self.calls.append({"details": search_logs_details, "limit": limit})
        return SimpleNamespace(data=SimpleNamespace(results=self._results))


async def test_noop_infra_log_query_adapter() -> None:
    """Verify NoOpInfraLogQueryAdapter reports disabled cleanly."""
    adapter = NoOpInfraLogQueryAdapter()
    enabled = adapter.is_enabled()
    assert enabled is False
    result = await adapter.query_logs(InfraLogQuery())
    assert result.enabled is False
    assert result.provider == "none"
    assert result.entries == ()


async def test_oci_infra_log_query_adapter_unconfigured(monkeypatch: Any) -> None:
    """Verify OciInfraLogQueryAdapter returns disabled when compartment is unset."""
    monkeypatch.delenv("HEXAQUEUE_OCI_COMPARTMENT_ID", raising=False)
    monkeypatch.delenv("OCI_COMPARTMENT_ID", raising=False)
    adapter = OciInfraLogQueryAdapter()
    enabled = adapter.is_enabled()
    assert enabled is False
    result = await adapter.query_logs(InfraLogQuery())
    assert result.enabled is False
    assert result.provider == "oci"


async def test_oci_infra_log_query_adapter_executes_and_normalizes() -> None:
    """Verify OciInfraLogQueryAdapter builds query and normalizes OCI records."""
    now_iso = datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC).isoformat()
    fake_client = _FakeOciSearchClient(
        results=[
            SimpleNamespace(
                data={
                    "logContent": {
                        "id": "log-1",
                        "source": "hq-worker-systemd-journal",
                        "time": now_iso,
                        "data": {
                            "hostname": "worker-a1-1",
                            "level": "INFO",
                            "message": "Lease acquired",
                        },
                    }
                }
            ),
            SimpleNamespace(
                data={
                    "logContent": {
                        "id": "log-2",
                        "source": "hq-worker-subnet-flow-logs",
                        "time": now_iso,
                        "data": {
                            "srcaddr": "10.0.2.15",
                            "action": "ACCEPT",
                        },
                    }
                }
            ),
        ]
    )
    adapter = OciInfraLogQueryAdapter(
        compartment_id="ocid1.compartment.oc1..example",
        log_group_id="ocid1.loggroup.oc1..example",
        search_client=fake_client,
    )
    enabled = adapter.is_enabled()
    assert enabled is True

    result = await adapter.query_logs(
        InfraLogQuery(
            source=InfraLogSource.WORKER_JOURNAL,
            node_id="worker-a1-1",
            text='error "quoted"',
            limit=25,
        )
    )
    assert result.enabled is True
    assert result.provider == "oci"
    assert len(result.entries) == 2
    assert result.entries[0].source == InfraLogSource.WORKER_JOURNAL
    assert result.entries[0].node_id == "worker-a1-1"
    assert result.entries[1].source == InfraLogSource.FLOW_LOG
    assert result.entries[1].ip_address == "10.0.2.15"
    assert len(fake_client.calls) == 1
