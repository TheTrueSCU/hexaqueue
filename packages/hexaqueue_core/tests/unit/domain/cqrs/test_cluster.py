"""Unit tests for cluster CQRS contracts."""

from hexaqueue_core.domain.cqrs.cluster import GetClusterHealthQuery


def test_cluster_contract_smoke() -> None:
    """Verify GetClusterHealthQuery instantiates cleanly."""
    obj = GetClusterHealthQuery()
    assert obj is not None
