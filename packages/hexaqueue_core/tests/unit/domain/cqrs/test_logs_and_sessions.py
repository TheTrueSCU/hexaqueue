"""Unit tests for logs_and_sessions CQRS contracts."""

from hexaqueue_core.domain.cqrs.logs_and_sessions import GetLogsQuery


def test_logs_and_sessions_contract_smoke() -> None:
    """Verify GetLogsQuery instantiates cleanly."""
    obj = GetLogsQuery(job_id="j1")
    assert obj is not None
