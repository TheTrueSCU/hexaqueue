"""Unit tests for _NodesAndPlacementMixin."""

from hexaqueue_server.adapters.local.nodes_and_placement import _NodesAndPlacementMixin


def test_nodes_and_placement_mixin_exists() -> None:
    """Verify _NodesAndPlacementMixin is importable."""
    assert _NodesAndPlacementMixin is not None
