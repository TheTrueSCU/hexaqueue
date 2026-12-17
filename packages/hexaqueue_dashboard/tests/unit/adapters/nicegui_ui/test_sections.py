"""Unit tests for nicegui_ui sections helpers."""

from hexaqueue_dashboard.adapters.nicegui_ui.sections import _TAB_SPECS


def test_tab_specs_non_empty() -> None:
    """Verify _TAB_SPECS defines expected dashboard tabs."""
    assert len(_TAB_SPECS) >= 5
