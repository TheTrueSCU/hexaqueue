"""Unit tests for nodes_view row builders."""

from hexaqueue_dashboard.adapters.ui.nodes_view.rows import build_node_rows


def test_build_node_rows_empty() -> None:
    """Verify build_node_rows returns empty list for no nodes."""
    assert build_node_rows([], []) == []
