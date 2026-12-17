"""Shared test doubles for pytest_hexaqueue plugin runner tests."""

from __future__ import annotations

import pytest


class FakeAsyncProc:
    """Minimal async subprocess stub for SSH tunnel tests."""

    returncode: int | None = None

    def terminate(self) -> None:
        self.returncode = 0

    async def wait(self) -> int:
        return 0


@pytest.fixture
def fake_async_proc() -> FakeAsyncProc:
    """Return a fresh FakeAsyncProc instance."""
    return FakeAsyncProc()
