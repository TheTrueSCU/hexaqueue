"""Unit tests for SplitJoinBarrierPort contract."""

import inspect

from hexastack_core.ports.composite import is_single_adapter_only

from hexaqueue_workflow.ports.barrier import SplitJoinBarrierPort


def test_cannot_instantiate_abstract_split_join_barrier_port() -> None:
    """Verify SplitJoinBarrierPort is an abstract interface."""
    assert inspect.isabstract(SplitJoinBarrierPort)
    assert "await_barrier" in SplitJoinBarrierPort.__abstractmethods__


def test_split_join_barrier_port_is_single_adapter_only() -> None:
    """Verify SplitJoinBarrierPort forbids compositing."""
    assert is_single_adapter_only(SplitJoinBarrierPort) is True
