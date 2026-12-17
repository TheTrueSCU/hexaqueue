"""Unit tests for _LeaseExecutionMixin."""

from hexaqueue_server.domain.lease_coordinator.leases import _LeaseExecutionMixin


def test_lease_execution_mixin_exposes_methods() -> None:
    """Verify _LeaseExecutionMixin exposes lease_slice."""
    assert hasattr(_LeaseExecutionMixin, "lease_slice")
