"""Unit tests for inspection_drawer stats helpers."""

from hexaqueue_dashboard.adapters.ui.inspection_drawer.stats import _compute_jobs_stats


def test_compute_jobs_stats_empty() -> None:
    """Verify _compute_jobs_stats handles empty job sequence."""
    stats = _compute_jobs_stats([])
    assert stats.total == 0
