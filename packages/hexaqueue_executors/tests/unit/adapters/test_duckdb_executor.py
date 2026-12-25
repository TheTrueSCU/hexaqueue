"""Unit tests for hexaqueue_executors.adapters.duckdb_executor."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from hexaqueue_executors.adapters.duckdb_executor import (
    HexaqueueDuckDBExecutor,
    plan_duckdb_partitions,
)
from hexaqueue_executors.adapters.in_memory import InMemoryExecutorTransport


def test_plan_duckdb_partitions() -> None:
    """plan_duckdb_partitions shards sources evenly and validates inputs."""
    assert plan_duckdb_partitions([]) == []
    assert plan_duckdb_partitions(["a", "b", "c", "d"], partitions=2) == (
        [("a", "c"), ("b", "d")]
    )
    with pytest.raises(ValueError, match="partitions"):
        plan_duckdb_partitions(["a"], partitions=0)


def test_duckdb_executor_matches_single_node_oracle(tmp_path: Path) -> None:
    """Partitioned DuckDB map-reduce matches single-node DuckDB aggregation."""
    files: list[str] = []
    for idx in range(2):
        path = tmp_path / f"part_{idx}.parquet"
        con = duckdb.connect(":memory:")
        con.execute(
            f"COPY (SELECT 'us' AS region, {idx + 1} AS amount UNION ALL SELECT 'eu', {idx + 10}) TO '{path}' (FORMAT PARQUET)"
        )
        con.close()
        files.append(str(path))

    executor = HexaqueueDuckDBExecutor(
        poll_interval_seconds=0.005,
        transport=InMemoryExecutorTransport(max_workers=2),
    )

    direct = executor.query("SELECT 42 AS answer")
    assert direct == [{"answer": 42}]

    partial = executor.query(
        "SELECT region, SUM(amount) AS total FROM read_parquet(?) GROUP BY region",
        sources=files,
        partitions=2,
    )
    totals: dict[str, int] = {}
    for row in partial:
        totals[str(row["region"])] = totals.get(str(row["region"]), 0) + int(
            row["total"]
        )
    assert totals == {"us": 3, "eu": 21}

    reduced = executor.map_reduce(
        files,
        lambda chunk: f"SELECT COUNT(*) AS cnt FROM read_parquet({list(chunk)!r})",  # noqa: S608
        partitions=2,
        reduce_fn=lambda rows: sum(int(r["cnt"]) for r in rows),
    )
    assert reduced == 4
