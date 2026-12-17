"""Unit tests for worker agent execution mixin."""

from hexaqueue_worker.adapters.agent.execution import _WorkerExecutionMixin


def test_worker_execution_mixin_exposes_methods() -> None:
    """Verify _WorkerExecutionMixin exposes execute_slice."""
    assert hasattr(_WorkerExecutionMixin, "execute_slice")
