"""Unit tests for hexaqueue_executors.domain.models."""

from __future__ import annotations

import pytest

from hexaqueue_executors.domain.models import (
    ExecutorConfig,
    ExecutorTaskState,
)


def test_task_state_terminal_flags() -> None:
    """Only COMPLETED, FAILED, and CANCELLED are terminal states."""
    assert ExecutorTaskState.PENDING.is_terminal is False
    assert ExecutorTaskState.RUNNING.is_terminal is False
    assert ExecutorTaskState.COMPLETED.is_terminal is True
    assert ExecutorTaskState.FAILED.is_terminal is True
    assert ExecutorTaskState.CANCELLED.is_terminal is True


def test_executor_config_validation() -> None:
    """ExecutorConfig rejects invalid URL, intervals, timeouts, and worker counts."""
    cfg = ExecutorConfig(cluster_url="http://localhost:8000", max_workers=4)
    assert cfg.max_workers == 4

    with pytest.raises(ValueError, match="cluster_url"):
        ExecutorConfig(cluster_url="  ")
    with pytest.raises(ValueError, match="poll_interval_seconds"):
        ExecutorConfig(poll_interval_seconds=0)
    with pytest.raises(ValueError, match="request_timeout_seconds"):
        ExecutorConfig(request_timeout_seconds=-1)
    with pytest.raises(ValueError, match="max_workers"):
        ExecutorConfig(max_workers=0)
