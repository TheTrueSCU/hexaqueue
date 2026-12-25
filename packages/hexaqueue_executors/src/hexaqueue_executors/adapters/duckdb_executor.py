"""DuckDB partitioned map-reduce SQL executor backed by HexaqueueExecutor.

Notes/Architectural Intent:
    Splits input dataset partitions across Hexaqueue workers so each partition
    runs in DuckDB's native C++ engine with zero Python GIL contention, then
    merges partial rows on the driver (optionally applying a reduce SQL query).
    Loads ``duckdb`` lazily via ``require_dependency``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from hexaqueue_core.utils.imports import require_dependency
from hexaqueue_executors.adapters.futures import HexaqueueExecutor
from hexaqueue_executors.ports.executor import ExecutorTransportPort


def plan_duckdb_partitions(
    sources: Sequence[str],
    partitions: int | None = None,
) -> list[tuple[str, ...]]:
    """Split input file paths or partition identifiers into balanced chunks.

    Args:
        sources: Ordered sequence of file paths or partition identifiers.
        partitions: Desired maximum number of partition chunks.

    Returns:
        List of non-empty partition tuples.

    Raises:
        ValueError: If ``partitions`` is specified and less than 1.
    """
    if partitions is not None and partitions < 1:
        raise ValueError("partitions must be >= 1")
    if not sources:
        return []
    bucket_count = min(len(sources), partitions) if partitions else len(sources)
    buckets: list[list[str]] = [[] for _ in range(bucket_count)]
    for idx, src in enumerate(sources):
        buckets[idx % bucket_count].append(src)
    return [tuple(bucket) for bucket in buckets if bucket]


def _execute_partition_sql(
    sql: str,
    partition_sources: tuple[str, ...],
) -> list[dict[str, Any]]:
    """Execute a SQL statement in an ephemeral in-memory DuckDB connection."""
    duckdb = require_dependency(
        "duckdb",
        extra="duckdb",
        package="hexaqueue-executors",
        feature_name="DuckDB partitioned query executor",
    )
    con = duckdb.connect(":memory:")
    try:
        relation = con.execute(sql, [list(partition_sources)])
        columns = [desc[0] for desc in (relation.description or ())]
        return [dict(zip(columns, row, strict=True)) for row in relation.fetchall()]
    finally:
        con.close()


class HexaqueueDuckDBExecutor:
    """Partitioned map-reduce DuckDB executor backed by ``HexaqueueExecutor``."""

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
        """Initialize the DuckDB executor.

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

    def map_reduce(
        self,
        sources: Sequence[str],
        sql_builder: Callable[[tuple[str, ...]], str],
        *,
        partitions: int | None = None,
        reduce_fn: Callable[[list[dict[str, Any]]], Any] | None = None,
    ) -> Any:
        """Run a partition-level DuckDB SQL query across workers and merge rows.

        Args:
            sources: Input file paths or partition tokens.
            sql_builder: Callable returning a SQL string for a partition tuple.
            partitions: Optional number of partition chunks.
            reduce_fn: Optional driver-side reducer over merged row dictionaries.

        Returns:
            Merged list of row dictionaries, or output of ``reduce_fn`` if supplied.

        Raises:
            MissingDependencyError: If ``duckdb`` is not installed.
        """
        duckdb = require_dependency(
            "duckdb",
            extra="duckdb",
            package="hexaqueue-executors",
            feature_name="DuckDB partitioned query executor",
        )
        chunks = plan_duckdb_partitions(sources, partitions=partitions)
        if not chunks:
            return reduce_fn([]) if reduce_fn is not None else []

        def _run_chunk(chunk: tuple[str, ...]) -> list[dict[str, Any]]:
            sql = sql_builder(chunk)
            con = duckdb.connect(":memory:")
            try:
                rel = con.execute(sql)
                cols = [desc[0] for desc in (rel.description or ())]
                return [dict(zip(cols, row, strict=True)) for row in rel.fetchall()]
            finally:
                con.close()

        merged: list[dict[str, Any]] = []
        with HexaqueueExecutor(
            cluster_url=self._cluster_url,
            pool=self._pool,
            team_id=self._team_id,
            max_workers=self._max_workers,
            poll_interval_seconds=self._poll_interval_seconds,
            transport=self._transport,
            close_transport=self._transport is None,
        ) as executor:
            futures = [executor.submit(_run_chunk, chunk) for chunk in chunks]
            for fut in futures:
                merged.extend(fut.result())

        return reduce_fn(merged) if reduce_fn is not None else merged

    def query(
        self,
        sql: str,
        *,
        sources: Sequence[str] | None = None,
        partitions: int | None = None,
    ) -> list[dict[str, Any]]:
        """Execute a single SQL query or parameterized partitioned scan.

        Args:
            sql: SQL statement. When ``sources`` is provided, the statement
                should accept a single parameter ``?`` containing the list of
                file paths assigned to that worker partition.
            sources: Optional input file paths to shard across workers.
            partitions: Optional maximum partition count.

        Returns:
            Consolidated list of row dictionaries.

        Raises:
            MissingDependencyError: If ``duckdb`` is not installed.
        """
        duckdb = require_dependency(
            "duckdb",
            extra="duckdb",
            package="hexaqueue-executors",
            feature_name="DuckDB partitioned query executor",
        )
        if not sources:
            con = duckdb.connect(":memory:")
            try:
                rel = con.execute(sql)
                cols = [desc[0] for desc in (rel.description or ())]
                return [dict(zip(cols, row, strict=True)) for row in rel.fetchall()]
            finally:
                con.close()

        chunks = plan_duckdb_partitions(sources, partitions=partitions)
        merged: list[dict[str, Any]] = []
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
                executor.submit(_execute_partition_sql, sql, chunk) for chunk in chunks
            ]
            for fut in futures:
                merged.extend(fut.result())
        return merged


__all__ = [
    "HexaqueueDuckDBExecutor",
    "plan_duckdb_partitions",
]
