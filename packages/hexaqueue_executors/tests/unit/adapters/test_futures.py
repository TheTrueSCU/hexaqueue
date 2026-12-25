"""Unit tests for hexaqueue_executors.adapters.futures."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from hexaqueue_executors.adapters.futures import HexaqueueExecutor
from hexaqueue_executors.adapters.in_memory import InMemoryExecutorTransport
from hexaqueue_executors.domain.models import ExecutorError


def _square(value: int) -> int:
    return value * value


def test_submit_map_and_exception_roundtrip() -> None:
    """HexaqueueExecutor mirrors concurrent.futures submit/map/exception behavior."""
    transport = InMemoryExecutorTransport(max_workers=2)
    with HexaqueueExecutor(transport=transport, poll_interval_seconds=0.01) as executor:
        fut = executor.submit(_square, 7)
        assert fut.result(timeout=2.0) == 49

        mapped = list(executor.map(_square, [1, 2, 3, 4]))
        assert mapped == [1, 4, 9, 16]

        def _bad_value() -> None:
            raise ValueError("nope")

        err_fut = executor.submit(_bad_value)
        with pytest.raises(ValueError, match="nope"):
            err_fut.result(timeout=2.0)

        class _CustomError(Exception):
            pass

        def _custom_fail() -> None:
            raise _CustomError("custom")

        custom_fut = executor.submit(_custom_fail)
        with pytest.raises(ExecutorError, match="_CustomError"):
            custom_fut.result(timeout=2.0)

    with pytest.raises(RuntimeError, match="shutdown"):
        executor.submit(_square, 1)


@given(
    values=st.lists(
        st.integers(min_value=-1000, max_value=1000), min_size=0, max_size=12
    )
)
@settings(max_examples=20, deadline=None)
def test_dual_oracle_matches_thread_pool_executor(values: list[int]) -> None:
    """HexaqueueExecutor.map produces identical output to ThreadPoolExecutor.map."""
    with (
        ThreadPoolExecutor(max_workers=2) as oracle,
        HexaqueueExecutor(
            transport=InMemoryExecutorTransport(max_workers=2),
            poll_interval_seconds=0.005,
        ) as hq_exec,
    ):
        expected = list(oracle.map(_square, values))
        actual = list(hq_exec.map(_square, values))
        assert actual == expected
