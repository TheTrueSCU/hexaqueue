"""Unit tests for hexaqueue_core.adapters.mesh exports."""

from hexaqueue_core.adapters import mesh


def test_mesh_exports() -> None:
    """Verify package exports InMemoryMeshAuthKeyAdapter."""
    assert mesh.__all__ == ["InMemoryMeshAuthKeyAdapter"]
