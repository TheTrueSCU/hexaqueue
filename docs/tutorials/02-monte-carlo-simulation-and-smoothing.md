# Tutorial 2: Parallel Monte-Carlo Simulation & Multi-Variable Smoothing

Welcome to Tutorial 2 for **Hexaqueue**!

In this guide, you will learn how to build a high-throughput **Monte-Carlo simulation workflow** with Hexaqueue. We will run parameter sweeps across multiple volatility/drift market regimes in parallel, and aggregate the resulting stochastic paths with moving average surface smoothing and 95% confidence bounds.

By the end of this tutorial, you will have:

- Built a pure domain model for stochastic simulation parameters (`SimulationParameters`, `TrajectorySample`, `SmoothedSurface`).
- Implemented Geometric Brownian Motion (GBM) simulation and statistical trajectory smoothing.
- Configured a multi-branch parallel DAG pipeline in YAML.
- Executed and inspected the simulation using the `hq` CLI developer toolchain.

---

## 1. Project Architecture

```text
examples/monte-carlo/
├── pipelines/
│   └── monte_carlo_simulation.yaml # Parameter sweep DAG pipeline with groups & collateral
├── src/monte_carlo/
│   ├── domain/                     # 1. Pure Domain Entities & Invariants
│   │   ├── __init__.py
│   │   └── models.py
│   ├── ports/                      # 2. Simulation & Smoothing Port Interfaces
│   │   ├── __init__.py
│   │   └── simulator.py
│   ├── adapters/                   # 3. Geometric Brownian Motion & Moving Average Smoother
│   │   ├── __init__.py
│   │   └── local.py
│   ├── infra/                      # 4. Pipeline Loader & Collateral Resolvers
│   │   ├── __init__.py
│   │   ├── runner.py
│   │   └── scripts.py
│   ├── __init__.py
│   └── cli.py                      # 5. Common Executable Collateral Runner Script
└── tests/
    └── unit/                       # 1:1 Parity Unit Tests
```

---

## 2. Stochastic Domain Models

Create `src/monte_carlo/domain/models.py`:

```python
--8<-- "examples/monte-carlo/src/monte_carlo/domain/models.py"
```

---

## 3. Simulator Ports & Local Engine Adapter

### Simulator Port (`src/monte_carlo/ports/simulator.py`)

```python
--8<-- "examples/monte-carlo/src/monte_carlo/ports/simulator.py"
```

### Local Engine Adapter (`src/monte_carlo/adapters/local.py`)

```python
--8<-- "examples/monte-carlo/src/monte_carlo/adapters/local.py"
```

---

## 4. Executable Collateral CLI (`src/monte_carlo/cli.py`)

Create `src/monte_carlo/cli.py` as an executable collateral script invoked by batch jobs for both simulation regimes and aggregation. We support an optional `--delay` argument (default `0.0`) so that pipeline runs can introduce deliberate delays (~1.5s) to enable live inspection and explainability queries:

```python
--8<-- "examples/monte-carlo/src/monte_carlo/cli.py"
```

---

## 5. Multi-Regime Job Group DAG Specification

Define three parallel parameter regimes in a nested `groups` block referencing the collateral script in `pipelines/monte_carlo_simulation.yaml`. Note the `--delay 1.5` parameter: this introduces a deliberate ~1.5s execution window per stage so developers can observe parallel multi-regime simulation and test CLI explainability commands:

```yaml
run:
  id: "monte-carlo-stochastic-sim"
  name: "Multi-Regime Monte-Carlo Simulation & Surface Smoothing"
  tags:
    - "simulation"
    - "monte-carlo"
    - "smoothing"
    - "collateral"
  env:
    SIM_DIR: "/tmp/mc_sim"
    SIM_SCRIPT: "../src/monte_carlo/cli.py"
  resources:
    cpus: 1
    ram_mb: 512
    scratch_mb: 100
    walltime_seconds: 15

groups:
  - id: "sim-regimes"
    name: "Stochastic Trajectory Simulation Regimes"
    params:
      - { regime: "low_vol", seed: 101, drift: 0.03, vol: 0.08, label: "Low Volatility" }
      - { regime: "mid_vol", seed: 202, drift: 0.05, vol: 0.18, label: "Medium Volatility" }
      - { regime: "high_vol", seed: 303, drift: 0.08, vol: 0.35, label: "High Volatility & Stress" }
    jobs:
      - id: "sim-regime-{{ regime }}"
        name: "Simulate {{ label }} Trajectories"
        command: "python {{ SIM_SCRIPT }} simulate --regime {{ regime }} --seed {{ seed }} --drift {{ drift }} --vol {{ vol }} --paths 50 --steps 100 --output-dir {{ SIM_DIR }} --delay 1.5"

jobs:
  - id: "smooth-and-aggregate"
    name: "Multi-Variable Smoothing & Statistical Aggregation"
    command: "python {{ SIM_SCRIPT }} aggregate --input-dir {{ SIM_DIR }} --regimes low_vol mid_vol high_vol --window 5 --delay 1.5"
    depends_on:
      - "sim-regimes"
```

---

## 6. Running and Inspecting via CLI

### 1. Submit and Watch Execution Live

```bash
uv run hq run submit examples/monte-carlo/pipelines/monte_carlo_simulation.yaml --watch
```

Output:
```text
✓ Run 'monte-carlo-stochastic-sim' submitted (4 jobs)
Run completed with status: SUCCEEDED
                     Run Status: monte-carlo-stochastic-sim
┏━━━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━┓
┃ Run ID            ┃ State ┃ Outcome   ┃ Total ┃ Completed ┃ Failed ┃ Pending ┃
┡━━━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━┩
│ monte-carlo-stoc… │ DONE  │ SUCCEEDED │   4   │     4     │   0    │    0    │
└───────────────────┴───────┴───────────┴───────┴───────────┴────────┴─────────┘
```

### 2. Free-Tier Safety Mode ($0 Cloud Spend Guard)

Clamp worker allocations and verify zero-cost boundary compliance:

```bash
uv run hq run submit examples/monte-carlo/pipelines/monte_carlo_simulation.yaml --watch --free-tier
```

### 3. Queue Explainability & Scheduling Diagnostics

Inspect scheduling decisions, dependencies, and fair-share trees:

```bash
# Query why aggregation job is waiting for regime simulations
uv run hq why smooth-and-aggregate

# Inspect priority math and dependency blockers
uv run hq explain smooth-and-aggregate

# View cluster fair-share hierarchy
uv run hq fairshare
```

### 4. Tail Execution Logs

```bash
uv run hq logs smooth-and-aggregate
```

---

## 7. Direct Programmatic Pipeline Composition in Python

Hexaqueue pipelines are not limited to declarative YAML files. You can compose and execute pipelines directly within your Python applications using domain models (`RunSpec`, `JobGroupSpec`, `JobTemplateSpec`, and `GroupExpansionEngine`):

### Programmatic Builder (`src/monte_carlo/infra/builder.py`)

```python
--8<-- "examples/monte-carlo/src/monte_carlo/infra/builder.py"
```

### Running Directly from Python (`run_programmatic.py`)

```python
--8<-- "examples/monte-carlo/run_programmatic.py"
```

Execute with:
```bash
uv run python examples/monte-carlo/run_programmatic.py
```

---

## 8. Running Unit & Parity Tests

Verify 100% test coverage and hexagonal boundary isolation using Hexaqual:

```bash
uv run hexaqual test run -e monte-carlo
```

---

## 9. Summary & Next Steps

### What You've Learned 🎓
- How to structure high-throughput parameter sweep simulation models.
- How to run multi-branch parallel pipelines using `groups` with template parameter expansion.
- How deliberate artificial delays make distributed parallel execution observable via the `hq` CLI.
- How to inspect scheduling explainability, fair-share status, and dependency graphs.
- How to compose and execute batch workflows directly in Python code without YAML.

### Up Next 🚀
- **Tutorial 3: Resolving the 100-Slot Monopoly with Fair-Share & Controlled Preemption**
