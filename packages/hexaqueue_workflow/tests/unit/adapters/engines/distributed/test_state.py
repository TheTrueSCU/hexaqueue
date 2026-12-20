"""Unit tests for shared distributed workflow engine state base."""

from hexaqueue_workflow.adapters.engines.distributed.state import _DistributedEngineBase


def test_distributed_engine_base_defaults() -> None:
    base = _DistributedEngineBase()
    assert base._config is not None
    assert base._controller is not None
    assert base._store is not None
    assert base._barrier is not None
    assert base._staging is not None
    assert base._submitted_runs == {}
