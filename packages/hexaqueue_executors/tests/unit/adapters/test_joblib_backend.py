"""Unit tests for hexaqueue_executors.adapters.joblib_backend."""

from __future__ import annotations

import types
from unittest.mock import patch

from hexaqueue_executors.adapters.in_memory import InMemoryExecutorTransport
from hexaqueue_executors.adapters.joblib_backend import (
    HexaqueueJoblibBackend,
    register_backend,
)


def test_effective_n_jobs_resolution() -> None:
    """effective_n_jobs handles positive, None, -1, and negative values."""
    backend = HexaqueueJoblibBackend(default_n_jobs=6)
    assert backend.effective_n_jobs(None) == 6
    assert backend.effective_n_jobs(-1) == 6
    assert backend.effective_n_jobs(-2) == 5
    assert backend.effective_n_jobs(3) == 3
    assert backend.effective_n_jobs(0) == 1


def test_apply_async_callback_and_terminate() -> None:
    """apply_async dispatches work through HexaqueueExecutor and invokes callbacks."""
    received: list[int] = []
    backend = HexaqueueJoblibBackend(
        default_n_jobs=2,
        poll_interval_seconds=0.005,
        transport=InMemoryExecutorTransport(max_workers=2),
    )
    assert backend.configure(n_jobs=-1, pool="ml") == 2

    handle = backend.apply_async(lambda: 21 * 2, callback=received.append)
    assert handle.get(timeout=2.0) == 42
    assert handle.ready() is True
    assert handle.successful() is True
    assert received == [42]

    backend.abort_everything()
    backend.terminate()


def test_register_backend_uses_require_dependency() -> None:
    """register_backend registers a ParallelBackendBase subclass with joblib."""
    registered: dict[str, object] = {}

    class _FakeBase:
        pass

    fake_joblib_parallel = types.SimpleNamespace(
        ParallelBackendBase=_FakeBase,
        register_parallel_backend=lambda name, cls, make_default=False: (
            registered.update({"name": name, "cls": cls, "make_default": make_default})
        ),
    )

    with patch(
        "hexaqueue_executors.adapters.joblib_backend.require_dependency",
        return_value=fake_joblib_parallel,
    ):
        backend_cls = register_backend("hexaqueue-test", make_default=True)

    assert issubclass(backend_cls, HexaqueueJoblibBackend)
    assert issubclass(backend_cls, _FakeBase)
    assert registered["name"] == "hexaqueue-test"
    assert registered["make_default"] is True
