"""Unit tests for hexaqueue_core.ports.infra_logs."""

from __future__ import annotations

import pytest

from hexaqueue_core.domain.infra_logs import InfraLogQuery, InfraLogQueryResult
from hexaqueue_core.ports.infra_logs import InfraLogQueryPort


class _StubInfraLogQueryAdapter(InfraLogQueryPort):
    """Minimal concrete adapter verifying InfraLogQueryPort contract."""

    def is_enabled(self) -> bool:
        return False

    async def query_logs(self, query: InfraLogQuery) -> InfraLogQueryResult:
        _ = query
        return InfraLogQueryResult(
            enabled=False, provider="none", status_message="disabled"
        )


@pytest.mark.asyncio
async def test_infra_log_query_port_contract() -> None:
    """Verify concrete subclass implements InfraLogQueryPort."""
    adapter = _StubInfraLogQueryAdapter()
    enabled = adapter.is_enabled()
    assert enabled is False
    result = await adapter.query_logs(InfraLogQuery())
    assert result.enabled is False
    assert result.entries == ()
