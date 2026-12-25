# ⚡ `hexaqueue-executors`

> Drop-in distributed executors for Python (`concurrent.futures.Executor`, and planned extras for `joblib`, `Optuna`, `DuckDB`, and `Polars`) backed by Hexaqueue.

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![Part of Hexaqueue](https://img.shields.io/badge/part%20of-hexaqueue-blue.svg)](https://dopplereffect.us/hexaqueue/)
[![Built with Hexastack](https://img.shields.io/badge/built%20with-hexastack-blueviolet.svg)](https://dopplereffect.us/hexastack/)
[![Governed by Hexaqual](https://img.shields.io/badge/governed%20by-hexaqual-10b981.svg)](https://dopplereffect.us/hexaqual/)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](../../LICENSE)

---

## 1. Popular Python Modules → Executor Compatibility Matrix

Many widely used Python libraries already delegate parallelism to a standard executor or plugin backend. `hexaqueue-executors` lets you offload those workloads to a Hexaqueue cluster with minimal code changes:

| Popular Python Module(s) | Underlying Executor / Hook | Hexaqueue Drop-In | Extra | Status |
|---|---|---|---|---|
| **Stdlib** (`concurrent.futures`), `asyncio` (`loop.run_in_executor`), **tqdm** (`contrib.concurrent`), **fsspec**, **Zarr**, **hexastack-flow** fan-out | `concurrent.futures.Executor` (PEP 3148: `submit`, `map`, `shutdown`) | `HexaqueueExecutor` | `hexaqueue-executors` *(core)* | **Available** |
| **scikit-learn** (`GridSearchCV`, `RandomizedSearchCV`, `cross_val_score`, `n_jobs=-1`), **imbalanced-learn**, **sktime**, **MNE-Python**, **statsmodels** | `joblib.parallel.ParallelBackendBase` (`joblib.parallel_backend`) | `HexaqueueJoblibBackend` | `hexaqueue-executors[joblib]` | **Available** (`#126`) |
| **Optuna** (`Study.optimize`), HPO sweeps for **XGBoost / LightGBM / PyTorch** | Trial runner (`n_jobs` / distributed study) | `HexaqueueStudyRunner` | `hexaqueue-executors[optuna]` | **Available** (`#127`) |
| **DuckDB** (Parquet/CSV/Arrow SQL analytics), **dbt-duckdb** batch transforms | Partitioned SQL map-reduce (zero-GIL C++) | `HexaqueueDuckDBExecutor` | `hexaqueue-executors[duckdb]` | **Available** (`#128`) |
| **Polars** (`LazyFrame.collect`), Arrow/Parquet ETL pipelines | Partitioned `LazyFrame` over Arrow IPC (zero-GIL Rust) | `HexaqueuePolarsExecutor` | `hexaqueue-executors[polars]` | **Available** (`#129`) |

---

## 2. Drop-In Replacement Examples

### `concurrent.futures.Executor` *(available now, zero heavy deps)*

```python
# Before:
# from concurrent.futures import ProcessPoolExecutor
# with ProcessPoolExecutor() as executor:
#     results = list(executor.map(process_chunk, items))

# After:
from hexaqueue_executors import HexaqueueExecutor

with HexaqueueExecutor(cluster_url="http://localhost:8000", team_id="core") as executor:
    results = list(executor.map(process_chunk, items))
```

### Local / Hermetic Testing (no server required)

```python
from hexaqueue_executors import HexaqueueExecutor, InMemoryExecutorTransport

with HexaqueueExecutor(transport=InMemoryExecutorTransport(max_workers=4)) as executor:
    futures = [executor.submit(pow, i, 2) for i in range(8)]
    squares = [f.result() for f in futures]
```

### `asyncio.loop.run_in_executor`

```python
import asyncio
from hexaqueue_executors import HexaqueueExecutor


async def main(items: list[int]) -> list[int]:
    loop = asyncio.get_running_loop()
    with HexaqueueExecutor(cluster_url="http://localhost:8000") as executor:
        return await asyncio.gather(
            *(loop.run_in_executor(executor, pow, x, 2) for x in items)
        )
```

### `scikit-learn` / `joblib` *(available with `[joblib]`, `#126`)*

```python
import joblib
from sklearn.model_selection import GridSearchCV
from hexaqueue_executors import register_backend

register_backend()

with joblib.parallel_backend("hexaqueue", cluster_url="http://localhost:8000"):
    GridSearchCV(estimator, param_grid, n_jobs=-1).fit(X, y)
```

### `DuckDB` partitioned SQL *(available with `[duckdb]`, `#128`)*

```python
from hexaqueue_executors import HexaqueueDuckDBExecutor

executor = HexaqueueDuckDBExecutor(cluster_url="http://localhost:8000")
rows = executor.query(
    sql="SELECT country, SUM(amount) AS total FROM read_parquet(?) GROUP BY country",
    sources=["part-0.parquet", "part-1.parquet"],
    partitions=2,
)
```

### `Polars` partitioned `LazyFrame` *(available with `[polars]`, `#129`)*

```python
import polars as pl
from hexaqueue_executors import HexaqueuePolarsExecutor

executor = HexaqueuePolarsExecutor(cluster_url="http://localhost:8000")
df = executor.collect_partitions(
    sources=["part-0.parquet", "part-1.parquet"],
    plan_builder=lambda files: pl.scan_parquet(list(files)).filter(
        pl.col("status") == 200
    ),
    partitions=2,
)
```

### `Optuna` distributed HPO *(available with `[optuna]`, `#127`)*

```python
import optuna
from hexaqueue_executors import HexaqueueStudyRunner

study = optuna.create_study(direction="minimize")
runner = HexaqueueStudyRunner(study, cluster_url="http://localhost:8000")
runner.optimize(
    lambda trial: (trial.suggest_float("x", -5.0, 5.0) - 2.0) ** 2,
    n_trials=20,
    n_jobs=4,
)
```

---

## 3. Architecture & Hexagonal Layout

```
hexaqueue_executors/
├── domain/     # ExecutorConfig, ExecutorTaskRequest, ExecutorTaskResult, ExecutorTaskState, errors
├── ports/      # ExecutorTransportPort (submit_task, poll_task, cancel_task, close)
└── adapters/
    ├── futures.py     # HexaqueueExecutor (PEP 3148 concurrent.futures.Executor)
    ├── http.py        # HttpExecutorTransport (stdlib urllib.request, zero heavy deps)
    └── in_memory.py   # InMemoryExecutorTransport (local & hermetic tests)
```

## 4. Installation

```bash
# Core (zero heavy third-party dependencies)
pip install hexaqueue-executors

# Via umbrella package
pip install "hexaqueue[executors]"
```
