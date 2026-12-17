"""Unit tests for nodes_view topology helpers."""

from hexaqueue_dashboard.adapters.ui.nodes_view.topology import (
    build_node_metrics_histogram_svg,
)


def test_build_node_metrics_histogram_svg_empty() -> None:
    """Verify build_node_metrics_histogram_svg handles empty metrics."""
    svg = build_node_metrics_histogram_svg([])
    assert "<svg" in svg
