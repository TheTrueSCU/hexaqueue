"""Unit tests for _ScalingMixin."""

from hexaqueue_server.domain.lease_coordinator.autoscaling import _ScalingMixin


def test_scaling_mixin_exposes_methods() -> None:
    """Verify _ScalingMixin exposes reconcile_capacity."""
    assert hasattr(_ScalingMixin, "reconcile_capacity")
