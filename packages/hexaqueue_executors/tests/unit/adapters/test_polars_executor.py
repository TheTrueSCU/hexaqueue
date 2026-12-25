"""Unit tests for hexaqueue_executors.adapters.polars_executor."""

from __future__ import annotations

from pathlib import Path

import polars as pl

from hexaqueue_executors.adapters.in_memory import InMemoryExecutorTransport
from hexaqueue_executors.adapters.polars_executor import HexaqueuePolarsExecutor


def test_polars_executor_matches_local_oracle(tmp_path: Path) -> None:
    """Partitioned LazyFrame execution matches local single-node collect()."""
    files: list[str] = []
    for idx in range(2):
        path = tmp_path / f"telemetry_{idx}.parquet"
        pl.DataFrame(
            {
                "id": [idx * 10 + 1, idx * 10 + 2],
                "status": [200, 500],
            }
        ).write_parquet(path)
        files.append(str(path))

    executor = HexaqueuePolarsExecutor(
        poll_interval_seconds=0.005,
        transport=InMemoryExecutorTransport(max_workers=2),
    )

    empty_df = executor.collect_partitions([], lambda chunk: pl.LazyFrame())
    assert empty_df.height == 0

    df = executor.collect_partitions(
        files,
        lambda chunk: pl.scan_parquet(list(chunk)).filter(pl.col("status") == 200),
        partitions=2,
    )
    oracle = pl.scan_parquet(files).filter(pl.col("status") == 200).collect()
    assert sorted(df["id"].to_list()) == sorted(oracle["id"].to_list())

    single = executor.collect(pl.LazyFrame({"x": [1, 2, 3]}).select(pl.col("x") * 2))
    assert single["x"].to_list() == [2, 4, 6]
