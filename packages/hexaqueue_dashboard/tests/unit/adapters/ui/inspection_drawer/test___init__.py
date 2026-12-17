"""Unit tests for inspection_drawer package exports."""

from hexaqueue_dashboard.adapters.ui import inspection_drawer


def test_inspection_drawer_exports() -> None:
    """Verify inspection_drawer exports drawer entrypoints."""
    assert callable(inspection_drawer.open_job_inspection_drawer)
    assert callable(inspection_drawer.open_run_inspection_drawer)
