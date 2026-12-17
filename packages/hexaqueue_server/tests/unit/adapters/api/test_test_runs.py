"""Unit tests for test_runs compatibility re-exports."""

from hexaqueue_server.adapters.api.test_runs import create_test_runs_router


def test_create_test_runs_router_reexport() -> None:
    """Verify create_test_runs_router is re-exported."""
    assert callable(create_test_runs_router)
