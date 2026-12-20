"""Unit tests for shared local scheduler controller state base."""

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_server.adapters.local.state import _LocalControllerBase


def test_local_controller_base_leader_transitions() -> None:
    base = _LocalControllerBase(
        queue=InMemoryJobQueueAdapter(),
        controller_id="ctrl-1",
    )
    assert base._is_active_leader is True
    assert base._active_leader is True

    base._handle_leader_deposed("ctrl-1")
    assert base._is_active_leader is False
    assert base._active_leader is False

    base._handle_leader_elected("ctrl-other")
    assert base._is_active_leader is False

    base._handle_leader_elected("ctrl-1")
    assert base._is_active_leader is True
    assert base._active_leader is True
