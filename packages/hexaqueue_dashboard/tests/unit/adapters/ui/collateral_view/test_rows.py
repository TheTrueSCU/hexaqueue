"""Unit tests for collateral_view row helpers."""

from hexaqueue_dashboard.adapters.ui.collateral_view.rows import _format_bytes_human


def test_format_bytes_human_units() -> None:
    """Verify _format_bytes_human formats bytes and kilobytes."""
    assert _format_bytes_human(512) == "512 B"
    assert _format_bytes_human(2048) == "2.0 KB"
