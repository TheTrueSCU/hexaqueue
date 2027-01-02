"""Property-based tests for hexaqueue_executors domain invariants."""

from __future__ import annotations

import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from hexaqueue_executors.adapters.in_memory import InMemoryExecutorTransport
from hexaqueue_executors.domain.models import (
    ExecutorConfig,
    ExecutorTaskRequest,
    ExecutorTaskResult,
    ExecutorTaskState,
)

_JSON_SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-1_000_000, max_value=1_000_000),
    st.text(max_size=32),
)


@given(state=st.sampled_from(list(ExecutorTaskState)))
def test_executor_task_state_terminal_partition(state: ExecutorTaskState) -> None:
    """is_terminal partitions ExecutorTaskState into terminal vs active states."""
    expected = state in {
        ExecutorTaskState.COMPLETED,
        ExecutorTaskState.FAILED,
        ExecutorTaskState.CANCELLED,
    }
    assert state.is_terminal is expected


@settings(max_examples=80, deadline=None)
@given(
    cluster_url=st.text(min_size=1, max_size=40).filter(lambda s: bool(s.strip())),
    poll_interval=st.floats(
        min_value=1e-6, max_value=60.0, allow_nan=False, allow_infinity=False
    ),
    timeout=st.floats(
        min_value=1e-6, max_value=3600.0, allow_nan=False, allow_infinity=False
    ),
    max_workers=st.one_of(st.none(), st.integers(min_value=1, max_value=256)),
)
def test_executor_config_accepts_valid_parameters(
    cluster_url: str,
    poll_interval: float,
    timeout: float,
    max_workers: int | None,
) -> None:
    """Valid positive intervals, timeouts, and worker counts construct cleanly."""
    cfg = ExecutorConfig(
        cluster_url=cluster_url,
        poll_interval_seconds=poll_interval,
        request_timeout_seconds=timeout,
        max_workers=max_workers,
    )
    assert cfg.cluster_url == cluster_url
    assert cfg.poll_interval_seconds > 0
    assert cfg.request_timeout_seconds > 0
    assert cfg.max_workers is None or cfg.max_workers >= 1


@settings(max_examples=60, deadline=None)
@given(
    bad_url=st.text(alphabet=" \t\n\r", max_size=8),
)
def test_executor_config_rejects_blank_url(bad_url: str) -> None:
    """Empty or whitespace-only cluster_url is always rejected."""
    with pytest.raises(ValueError, match="cluster_url"):
        ExecutorConfig(cluster_url=bad_url)


@settings(max_examples=60, deadline=None)
@given(
    bad_interval=st.floats(max_value=0.0, allow_nan=False, allow_infinity=False),
)
def test_executor_config_rejects_non_positive_poll_interval(
    bad_interval: float,
) -> None:
    """Non-positive poll_interval_seconds is always rejected."""
    with pytest.raises(ValueError, match="poll_interval_seconds"):
        ExecutorConfig(poll_interval_seconds=bad_interval)


@settings(max_examples=60, deadline=None)
@given(
    bad_timeout=st.floats(max_value=0.0, allow_nan=False, allow_infinity=False),
)
def test_executor_config_rejects_non_positive_timeout(bad_timeout: float) -> None:
    """Non-positive request_timeout_seconds is always rejected."""
    with pytest.raises(ValueError, match="request_timeout_seconds"):
        ExecutorConfig(request_timeout_seconds=bad_timeout)


@settings(max_examples=50, deadline=None)
@given(bad_workers=st.integers(max_value=0))
def test_executor_config_rejects_non_positive_max_workers(bad_workers: int) -> None:
    """max_workers < 1 is always rejected."""
    with pytest.raises(ValueError, match="max_workers"):
        ExecutorConfig(max_workers=bad_workers)


@settings(max_examples=60, deadline=None)
@given(
    task_id=st.text(min_size=1, max_size=24),
    value=_JSON_SCALARS,
    metadata=st.lists(
        st.tuples(st.text(min_size=1, max_size=12), st.text(max_size=12)),
        max_size=4,
    ),
)
def test_in_memory_transport_submit_and_result_roundtrip(
    task_id: str,
    value: object,
    metadata: list[tuple[str, str]],
) -> None:
    """InMemoryExecutorTransport executes submitted tasks and preserves JSON payloads."""
    import time

    transport = InMemoryExecutorTransport(max_workers=2)
    try:
        payload = json.dumps({"value": value}).encode("utf-8")
        req = ExecutorTaskRequest(
            task_id=task_id,
            callable_name="echo",
            payload_json=payload,
            metadata=tuple(metadata),
        )
        submitted_id = transport.submit_task(req, lambda v: {"value": v}, (value,), {})
        assert submitted_id == task_id

        result = transport.poll_task(task_id)
        deadline = time.monotonic() + 2.0
        while not result.state.is_terminal and time.monotonic() < deadline:
            time.sleep(0.005)
            result = transport.poll_task(task_id)

        assert isinstance(result, ExecutorTaskResult)
        assert result.task_id == task_id
        assert result.state == ExecutorTaskState.COMPLETED
        assert result.result_json is not None
        assert json.loads(result.result_json.decode("utf-8")) == {"value": value}
    finally:
        transport.close(wait=True)
