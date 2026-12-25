"""Polars partitioned LazyFrame executor backed by HexaqueueExecutor.

Notes/Architectural Intent:
    Partitions input file paths or slices across Hexaqueue workers so each
    partition executes in Polars' native Rust engine without Python GIL
    contention, returning Arrow/JSON-safe partition results merged into a
    single ``polars.DataFrame``. Loads ``polars`` lazily via
    ``require_dependency``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from hexaqueue_core.utils.imports import require_dependency
from hexaqueue_executors.adapters.duckdb_executor import plan_duckdb_partitions
from hexaqueue_executors.adapters.futures import HexaqueueExecutor
from hexaqueue_executors.ports.executor import ExecutorTransportPort


def _collect_partition_records(
    plan_builder: Callable[[tuple[str, ...]], Any],
    chunk: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Evaluate a Polars LazyFrame partition and return JSON-safe row dicts."""
    lf = plan_builder(chunk)
    df = lf.collect()
    return df.to_dicts()


class HexaqueuePolarsExecutor:
    """Partitioned Polars ``LazyFrame`` runner backed by ``HexaqueueExecutor``."""

    def __init__(
        self,
        *,
        cluster_url: str = "http://localhost:8000",
        pool: str | None = None,
        team_id: str | None = None,
        max_workers: int | None = None,
        poll_interval_seconds: float = 0.05,
        transport: ExecutorTransportPort | None = None,
    ) -> None:
        """Initialize the Polars executor.

        Args:
            cluster_url: Base URL of the Hexaqueue controller.
            pool: Optional compute pool name.
            team_id: Optional team identifier for ``TEAM``-scoped execution.
            max_workers: Optional concurrency cap.
            poll_interval_seconds: Polling cadence for remote task status.
            transport: Optional custom ``ExecutorTransportPort`` (e.g. in-memory).
        """
        self._cluster_url = cluster_url
        self._pool = pool
        self._team_id = team_id
        self._max_workers = max_workers
        self._poll_interval_seconds = poll_interval_seconds
        self._transport = transport

    def collect_partitions(
        self,
        sources: Sequence[str],
        plan_builder: Callable[[tuple[str, ...]], Any],
        *,
        partitions: int | None = None,
    ) -> Any:
        """Collect a partitioned Polars ``LazyFrame`` plan across workers.

        Args:
            sources: Input file paths or partition identifiers.
            plan_builder: Callable turning a partition tuple into a ``polars.LazyFrame``.
            partitions: Optional maximum number of partition chunks.

        Returns:
            Consolidated ``polars.DataFrame``.

        Raises:
            MissingDependencyError: If ``polars`` is not installed.
        """
        pl = require_dependency(
            "polars",
            extra="polars",
            package="hexaqueue-executors",
            feature_name="Polars partitioned LazyFrame executor",
        )
        chunks = plan_duckdb_partitions(sources, partitions=partitions)
        if not chunks:
            return pl.DataFrame()

        frames: list[Any] = []
        with HexaqueueExecutor(
            cluster_url=self._cluster_url,
            pool=self._pool,
            team_id=self._team_id,
            max_workers=self._max_workers,
            poll_interval_seconds=self._poll_interval_seconds,
            transport=self._transport,
            close_transport=self._transport is None,
        ) as executor:
            futures = [
                executor.submit(_collect_partition_records, plan_builder, chunk)
                for chunk in chunks
            ]
            for fut in futures:
                rows = fut.result()
                if rows:
                    frames.append(pl.DataFrame(rows))

        return pl.concat(frames, how="vertical_relaxed") if frames else pl.DataFrame()

    def collect(self, lazy_frame: Any) -> Any:
        """Collect a single Polars ``LazyFrame`` via ``HexaqueueExecutor``.

        Args:
            lazy_frame: ``polars.LazyFrame`` to evaluate.

        Returns:
            Materialized ``polars.DataFrame``.

        Raises:
            MissingDependencyError: If ``polars`` is not installed.
        """
        pl = require_dependency(
            "polars",
            extra="polars",
            package="hexaqueue-executors",
            feature_name="Polars partitioned LazyFrame executor",
        )
        with HexaqueueExecutor(
            cluster_url=self._cluster_url,
            pool=self._pool,
            team_id=self._team_id,
            max_workers=self._max_workers,
            poll_interval_seconds=self._poll_interval_seconds,
            transport=self._transport,
            close_transport=self._transport is None,
        ) as executor:
            rows = executor.submit(lambda: lazy_frame.collect().to_dicts()).result()
        return pl.DataFrame(rows) if rows else pl.DataFrame()


__all__ = [
    "HexaqueuePolarsExecutor",
]
