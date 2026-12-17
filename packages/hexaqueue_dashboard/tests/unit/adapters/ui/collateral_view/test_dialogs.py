"""Unit tests for collateral_view dialog helpers."""

from hexaqueue_dashboard.adapters.ui.collateral_view.dialogs import (
    _parse_optional_pos_int_input,
)


def test_parse_optional_pos_int_input_cases() -> None:
    """Verify _parse_optional_pos_int_input handles empty and positive ints."""
    assert _parse_optional_pos_int_input("") is None
    assert _parse_optional_pos_int_input("42") == 42
