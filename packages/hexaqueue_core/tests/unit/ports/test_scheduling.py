"""Unit tests for BatchSchedulerPort interface."""

import inspect

from hexastack_core.ports.composite import is_single_adapter_only

from hexaqueue_core.ports.scheduling import BatchSchedulerPort


def test_batch_scheduler_port_is_abstract() -> None:
    """Verify BatchSchedulerPort is an abstract interface."""
    assert inspect.isabstract(BatchSchedulerPort)
    assert "schedule_cycle" in BatchSchedulerPort.__abstractmethods__


def test_batch_scheduler_port_is_single_adapter_only() -> None:
    """Verify BatchSchedulerPort forbids compositing."""
    assert is_single_adapter_only(BatchSchedulerPort) is True
