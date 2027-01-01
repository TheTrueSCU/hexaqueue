"""Unit tests for hexaqueue_server.adapters.mesh exports."""

from hexaqueue_server.adapters import mesh


def test_mesh_exports() -> None:
    """Verify package exports TailscaleOAuthKeyAdapter."""
    assert mesh.__all__ == ["TailscaleOAuthKeyAdapter"]
