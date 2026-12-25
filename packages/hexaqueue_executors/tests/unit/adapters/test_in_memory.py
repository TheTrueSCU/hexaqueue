"""Unit tests for hexaqueue_executors.adapters.in_memory."""

from __future__ import annotations

import json
import time

import pytest

from hexaqueue_executors.adapters.in_memory import InMemoryExecutorTransport
from hexaqueue_executors.domain.models import ExecutorTaskRequest, ExecutorTaskState


def test_in_memory_transport_completes_and_fails() -> None:
    """Transport executes callables, records JSON results, and captures failures."""
    transport = InMemoryExecutorTransport(max_workers=2)
    try:
        req_ok = ExecutorTaskRequest(
            task_id="t-ok",
            callable_name="add",
            payload_json=b"{}",
        )
        transport.submit_task(req_ok, lambda a, b: a + b, (2, 3), {})
        deadline = time.monotonic() + 2.0
        while not (snap := transport.poll_task("t-ok")).state.is_terminal:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert snap.state is ExecutorTaskState.COMPLETED
        assert json.loads((snap.result_json or b"null").decode("utf-8")) == 5

        req_err = ExecutorTaskRequest(
            task_id="t-err",
            callable_name="boom",
            payload_json=b"{}",
        )

        def _fail() -> None:
            raise ValueError("bad input")

        transport.submit_task(req_err, _fail, (), {})
        while not (snap_err := transport.poll_task("t-err")).state.is_terminal:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert snap_err.state is ExecutorTaskState.FAILED
        assert snap_err.error_type == "ValueError"
        assert snap_err.error_message == "bad input"

        with pytest.raises(KeyError):
            transport.poll_task("unknown")
        assert transport.cancel_task("unknown") is False
    finally:
        transport.close(wait=True)
