"""Unit tests for collateral_view package exports."""

from hexaqueue_dashboard.adapters.ui import collateral_view


def test_collateral_view_exports() -> None:
    """Verify collateral_view package exposes expected symbols."""
    assert callable(collateral_view.render_collateral_section)
    assert callable(collateral_view.build_collateral_rows)
