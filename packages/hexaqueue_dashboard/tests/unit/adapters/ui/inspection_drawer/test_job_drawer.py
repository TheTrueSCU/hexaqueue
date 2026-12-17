"""Unit tests for job_drawer module."""

from hexaqueue_dashboard.adapters.ui.inspection_drawer.job_drawer import (
    open_job_inspection_drawer,
)


def test_open_job_inspection_drawer_callable() -> None:
    """Verify open_job_inspection_drawer is callable."""
    assert callable(open_job_inspection_drawer)
