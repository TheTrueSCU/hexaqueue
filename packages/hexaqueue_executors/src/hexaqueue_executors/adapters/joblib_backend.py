"""Joblib parallel backend adapter delegating tasks to HexaqueueExecutor.

Notes/Architectural Intent:
    Keeps ``hexaqueue-executors`` zero-dependency by importing ``joblib``
    lazily via ``require_dependency`` only when registering or activating the
    ``joblib.parallel_backend("hexaqueue")`` hook.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from hexaqueue_core.utils.imports import require_dependency
from hexaqueue_executors.adapters.futures import HexaqueueExecutor
from hexaqueue_executors.ports.executor import ExecutorTransportPort


class _FutureAsyncResult:
    """Minimal ``apply_async`` handle exposing ``get()`` for Joblib consumers."""

    def __init__(self, future: Future[Any]) -> None:
        self._future = future

    def get(self, timeout: float | None = None) -> Any:
        """Block until the underlying task completes and return its result."""
        return self._future.result(timeout=timeout)

    def ready(self) -> bool:
        """Return True when the underlying future has completed."""
        return self._future.done()

    def successful(self) -> bool:
        """Return True when the future completed without raising an exception."""
        return (
            self._future.done()
            and not self._future.cancelled()
            and self._future.exception() is None
        )


class HexaqueueJoblibBackend:
    """Joblib-compatible parallel backend backed by ``HexaqueueExecutor``.

    Notes/Architectural Intent:
        Implements the core ``joblib.parallel.ParallelBackendBase`` lifecycle
        (``effective_n_jobs``, ``configure``, ``apply_async``, ``abort_everything``,
        ``terminate``) so ``scikit-learn`` (``GridSearchCV``, ``cross_val_score``,
        ``n_jobs=-1``) and other Joblib consumers run on Hexaqueue with zero
        changes to estimator code.
    """

    def __init__(
        self,
        *,
        cluster_url: str = "http://localhost:8000",
        pool: str | None = None,
        team_id: str | None = None,
        default_n_jobs: int = 4,
        poll_interval_seconds: float = 0.05,
        transport: ExecutorTransportPort | None = None,
    ) -> None:
        """Initialize the Joblib backend.

        Args:
            cluster_url: Base URL of the Hexaqueue controller.
            pool: Optional compute pool name.
            team_id: Optional team identifier for ``TEAM``-scoped execution.
            default_n_jobs: Effective parallelism reported when ``n_jobs=-1``.
            poll_interval_seconds: Polling interval for remote task status.
            transport: Optional custom ``ExecutorTransportPort`` (e.g. in-memory).
        """
        self._cluster_url = cluster_url
        self._pool = pool
        self._team_id = team_id
        self._default_n_jobs = max(1, default_n_jobs)
        self._poll_interval_seconds = poll_interval_seconds
        self._transport = transport
        self._executor: HexaqueueExecutor | None = None
        self._active_futures: list[Future[Any]] = []

    def _get_executor(self) -> HexaqueueExecutor:
        if self._executor is None:
            self._executor = HexaqueueExecutor(
                cluster_url=self._cluster_url,
                pool=self._pool,
                team_id=self._team_id,
                max_workers=self._default_n_jobs,
                poll_interval_seconds=self._poll_interval_seconds,
                transport=self._transport,
            )
        return self._executor

    def effective_n_jobs(self, n_jobs: int | None = None) -> int:
        """Resolve effective worker count for Joblib's ``n_jobs`` parameter.

        Args:
            n_jobs: Requested Joblib worker count (``None`` or ``-1`` uses default).

        Returns:
            Positive effective parallelism count.
        """
        if n_jobs is None or n_jobs == -1:
            return self._default_n_jobs
        if n_jobs < -1:
            return max(1, self._default_n_jobs + 1 + n_jobs)
        return max(1, n_jobs)

    def configure(
        self,
        n_jobs: int = 1,
        parallel: Any = None,
        prefer: str | None = None,
        require: str | None = None,
        **backend_args: Any,
    ) -> int:
        """Configure backend options and return effective worker count."""
        if "cluster_url" in backend_args:
            self._cluster_url = str(backend_args["cluster_url"])
        if "pool" in backend_args:
            self._pool = backend_args["pool"]
        if "team_id" in backend_args:
            self._team_id = backend_args["team_id"]
        if "transport" in backend_args:
            self._transport = backend_args["transport"]
        self._get_executor()
        return self.effective_n_jobs(n_jobs)

    def apply_async(
        self,
        func: Callable[[], Any],
        callback: Callable[[Any], None] | None = None,
    ) -> _FutureAsyncResult:
        """Submit a zero-argument Joblib batch callable to Hexaqueue.

        Args:
            func: Batch callable produced by Joblib.
            callback: Optional completion callback receiving the batch result.

        Returns:
            Async result handle exposing ``get()``, ``ready()``, and ``successful()``.
        """
        future = self._get_executor().submit(func)
        self._active_futures.append(future)
        if callback is not None:

            def _invoke_callback(done_fut: Future[Any]) -> None:
                if not done_fut.cancelled() and done_fut.exception() is None:
                    callback(done_fut.result())

            future.add_done_callback(_invoke_callback)
        return _FutureAsyncResult(future)

    def abort_everything(self, ensure_ready: bool = True) -> None:
        """Cancel all active futures and reset executor state if requested."""
        for fut in self._active_futures:
            fut.cancel()
        self._active_futures.clear()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    def terminate(self) -> None:
        """Shut down the underlying ``HexaqueueExecutor`` cleanly."""
        if self._executor is not None:
            self._executor.shutdown(wait=True)
            self._executor = None
        self._active_futures.clear()


def register_backend(
    name: str = "hexaqueue",
    *,
    make_default: bool = False,
) -> type[Any]:
    """Register the Hexaqueue backend with ``joblib.parallel``.

    Args:
        name: Backend name used in ``joblib.parallel_backend(name, ...)``.
        make_default: When True, make this backend Joblib's process default.

    Returns:
        Registered ``ParallelBackendBase`` subclass.

    Raises:
        MissingDependencyError: If ``joblib`` is not installed.
    """
    joblib_parallel = require_dependency(
        "joblib.parallel",
        extra="joblib",
        package="hexaqueue-executors",
        feature_name="Joblib parallel backend",
    )
    base_cls = joblib_parallel.ParallelBackendBase

    class _RegisteredHexaqueueBackend(HexaqueueJoblibBackend, base_cls):  # type: ignore[misc,valid-type]
        """Joblib ParallelBackendBase subclass backed by HexaqueueExecutor."""

    joblib_parallel.register_parallel_backend(
        name,
        _RegisteredHexaqueueBackend,
        make_default=make_default,
    )
    return _RegisteredHexaqueueBackend


__all__ = [
    "HexaqueueJoblibBackend",
    "register_backend",
]
