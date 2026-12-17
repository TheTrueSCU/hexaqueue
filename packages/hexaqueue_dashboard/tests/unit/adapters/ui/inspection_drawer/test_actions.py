"""Unit tests for inspection_drawer lifecycle actions."""

from hexaqueue_dashboard.adapters.ui.inspection_drawer.actions import (
    _count_non_terminal_downstream_dependents,
)


def test_count_non_terminal_downstream_dependents_empty() -> None:
    """Verify _count_non_terminal_downstream_dependents returns 0 on empty list."""
    assert _count_non_terminal_downstream_dependents("j1", None, []) == 0
