"""Unit tests for cluster API request models."""

from hexaqueue_server.adapters.api.cluster.models import ClusterIntakeUpdateRequest


def test_cluster_intake_update_request_smoke() -> None:
    """Verify ClusterIntakeUpdateRequest constructs."""
    req = ClusterIntakeUpdateRequest(accepting_jobs=True)
    assert req.accepting_jobs is True
