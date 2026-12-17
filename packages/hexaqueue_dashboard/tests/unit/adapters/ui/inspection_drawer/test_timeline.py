"""Unit tests for inspection_drawer timeline helpers."""

from hexaqueue_dashboard.adapters.ui.inspection_drawer.timeline import _fmt_ts


def test_fmt_ts_none() -> None:
    """Verify _fmt_ts formats None as dash."""
    assert _fmt_ts(None) == "unknown"
