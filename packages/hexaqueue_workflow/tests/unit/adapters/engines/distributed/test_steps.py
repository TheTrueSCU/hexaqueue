"""Unit tests for distributed engine step execution mixin."""

from hexaqueue_workflow.adapters.engines.distributed.steps import _DistributedStepMixin


def test_distributed_step_mixin_exposes_methods() -> None:
    """Verify _DistributedStepMixin exposes workflow and step execution methods."""
    assert hasattr(_DistributedStepMixin, "_execute_workflow")
    assert hasattr(_DistributedStepMixin, "_execute_step")
    assert hasattr(_DistributedStepMixin, "_execute_mapped_step")
