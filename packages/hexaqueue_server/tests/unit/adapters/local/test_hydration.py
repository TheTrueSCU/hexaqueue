"""Unit tests for _HydrationAndRunsMixin."""

from hexaqueue_server.adapters.local.hydration import _HydrationAndRunsMixin


def test_hydration_mixin_exists() -> None:
    """Verify _HydrationAndRunsMixin is importable."""
    assert _HydrationAndRunsMixin is not None
