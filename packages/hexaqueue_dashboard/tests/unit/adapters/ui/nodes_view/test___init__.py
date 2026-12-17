"""Unit tests for nodes_view package exports."""

from hexaqueue_dashboard.adapters.ui import nodes_view


def test_nodes_view_exports() -> None:
    """Verify nodes_view exports expected symbols."""
    assert callable(nodes_view.render_nodes_section)
    assert callable(nodes_view.build_node_rows)
