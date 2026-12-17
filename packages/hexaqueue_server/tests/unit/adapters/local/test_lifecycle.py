"""Unit tests for _JobLifecycleMixin."""

from hexaqueue_server.adapters.local.lifecycle import _JobLifecycleMixin


def test_lifecycle_mixin_exists() -> None:
    """Verify _JobLifecycleMixin is importable."""
    assert _JobLifecycleMixin is not None
