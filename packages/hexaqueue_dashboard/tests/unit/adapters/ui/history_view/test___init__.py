"""Unit tests for history_view package re-exports."""

from hexaqueue_dashboard.adapters.ui import history_view


def test_history_view_exports() -> None:
    """Verify history_view re-exports its public API symbols."""
    assert "render_history_section" in history_view.__all__
    assert "filter_history_runs" in history_view.__all__
    assert "compute_history_analytics" in history_view.__all__
