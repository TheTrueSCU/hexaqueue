"""Shared test doubles for hexaqueue_cli command unit tests."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest


def FakeWorkerAgentFactory(captured_configs: list[Any], pid_file: Path) -> type[Any]:
    """Create a WorkerAgent stub capturing configs."""

    class _FakeWorkerAgent:
        def __init__(self, config: Any, **_kwargs: Any) -> None:
            captured_configs.append(config)

        def stop(self) -> None:
            pass

        async def run(self) -> None:
            assert pid_file.is_file()

    return _FakeWorkerAgent


@pytest.fixture
def fake_worker_agent_factory() -> Callable[[list[Any], Path], type[Any]]:
    """Return the FakeWorkerAgentFactory helper."""
    return FakeWorkerAgentFactory
