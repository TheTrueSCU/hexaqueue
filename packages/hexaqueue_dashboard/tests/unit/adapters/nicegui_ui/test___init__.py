"""Unit tests for nicegui_ui package exports."""

from hexaqueue_dashboard.adapters import nicegui_ui


def test_nicegui_ui_exports() -> None:
    """Verify nicegui_ui package exposes mount_dashboard_ui."""
    assert callable(nicegui_ui.mount_dashboard_ui)
