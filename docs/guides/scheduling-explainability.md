# Scheduling Decision Explainability & Fair-Share Math Guide

> Deep transparency and mathematical explainability into Hexaqueue's hierarchical fair-share scheduler.

---

## 1. Why Is My Job Pending? (`hq why`)

When submitting large workloads to a shared HPC compute cluster, jobs may wait in the queue. Instead of opaque status flags, Hexaqueue provides the `hq why` command to deliver instant, human-readable diagnoses of dispatch bottlenecks:

```bash
hq why transformer-layer-shard
```

Example Output:
```
Why Pending: Job 'transformer-layer-shard' is waiting for 4 available GPUs on worker node pool 'gpu-a100'.
```

---

## 2. Multi-Factor Scheduling Decision Breakdown (`hq explain`)

To inspect the mathematical formula and factor weights used by the priority engine, run `hq explain`:

```bash
hq explain transformer-layer-shard
```

The report breaks down:
- **Fair-Share Factor ($f_{\text{fs}}$)**: Based on hierarchical organization usage decay (detailed in Section 3).
- **Job Age Factor ($f_{\text{age}}$)**: Linear scaling preventing starvation of long-waiting jobs.
- **Partition Weight ($f_{\text{partition}}$)**: Administrative priority assigned to the target queue.
- **Resource Blockers**: Exact list of worker constraints preventing immediate dispatch.

---

## 3. Hierarchical Fair-Share Tree (`hq fairshare` & `hq quota`)

Inspect the hierarchical organization tree, decay half-life, and accumulated compute units across teams:

```bash
hq fairshare
hq quota
```

All fair-share math is implemented in [`hexaqueue_core/domain/fairshare.py`](https://github.com/TheTrueSCU/hexaqueue/blob/main/packages/hexaqueue_core/src/hexaqueue_core/domain/fairshare.py) using the Slurm/LSF fair-tree formulation.

### 3.1 Exponential Half-Life Decay

Every node tracks decayed historical usage $U$ and the timestamp $t_0$ when decay was last applied. At evaluation time $t$ ($\Delta t = t - t_0 > 0$), usage decays continuously:

$$
U(t) = U(t_0) \cdot e^{-\lambda \Delta t}, \qquad \lambda = \frac{\ln 2}{t_{1/2}}
$$

- Default half-life: $t_{1/2} = 604800\,\text{s}$ (**7 days**).
- Dormant accounts automatically fade toward zero usage and regain maximum scheduling priority ($F \to 1.0$).

### 3.2 Hierarchical Usage Propagation

When a leaf account consumes $\Delta u \ge 0$ resource units (`record_usage`), that delta is added to the leaf **and propagated upward through every ancestor** up to `root`.

In the controller's live tree (`ClusterCqrsMixin.handle_get_fairshare_tree`), each counted job contributes:

$$
\Delta u = \max(\text{job.resources.cpus},\; 1.0)
$$

Completed jobs (`DONE`, `CLEANUP`) are recorded at $\min(\text{updated\_at}, \text{now})$ so historical usage decays over time rather than staying pinned to the current timestamp.

### 3.3 Normalized Share Distribution

Each node has a positive relative weight `shares` ($> 0$, default `1.0`). Normalized global entitlement $S_{\text{norm}}$ is partitioned recursively top-down from `root`:

$$
S_{\text{norm}}(\text{root}) = 1.0, \qquad
S_{\text{norm}}(c) = S_{\text{norm}}(p) \cdot \frac{\text{shares}(c)}{\sum_{k \in \text{children}(p)} \text{shares}(k)}
$$

### 3.4 Fair-Share Factor ($F$)

For any node $n$ with decayed usage $U_n$, root usage $U_{\text{root}}$, and normalized share $S_{\text{norm}}(n)$:

$$
\text{actual\_usage\_fraction} = \frac{U_n}{U_{\text{root}}}, \qquad
\text{ratio} = \frac{\text{actual\_usage\_fraction}}{S_{\text{norm}}(n)}, \qquad
F(n) = 2^{-\text{ratio}}
$$

| Condition | Ratio | Fair-Share Factor $F(n)$ |
| :--- | :---: | :---: |
| Node not in tree, $U_{\text{root}} = 0$, or $U_n = 0$ | $0$ | `1.000` (maximum priority) |
| Consuming half of target share | $0.5$ | `0.707` |
| Consuming **exact** target share | $1.0$ | `0.500` |
| Consuming $2\times$ target share | $2.0$ | `0.250` |
| Heavy sustained consumption | $\gg 1$ | $\to 0.000$ (smooth decay, no hard cutoff) |
| Zero target share ($S_{\text{norm}}(n) \le 0$) | — | `0.000` |

### 3.5 Worked Example

Suppose `root` has two equal sibling accounts (`alice` and `bob`, each with `shares = 1.0`, so $S_{\text{norm}}(\text{alice}) = S_{\text{norm}}(\text{bob}) = 0.5$):

- `alice` runs jobs totaling `75` CPU-units; `bob` runs `25` CPU-units ($U_{\text{root}} = 100$).
- For `alice`: actual fraction = $75 / 100 = 0.75$, ratio = $0.75 / 0.5 = 1.5$, so $F(\text{alice}) = 2^{-1.5} \approx \mathbf{0.354}$.
- For `bob`: actual fraction = $25 / 100 = 0.25$, ratio = $0.25 / 0.5 = 0.5$, so $F(\text{bob}) = 2^{-0.5} \approx \mathbf{0.707}$.
- After 7 idle days ($t_{1/2}$), both usages halve (`37.5` and `12.5`), leaving the *relative* ratio unchanged until new jobs arrive — if `charlie` then joins with `0` usage, `charlie` starts at $F = 1.0$.

---

## 4. Pool-Scoped Fair Share (`PERSONAL`, `TEAM`, `SHARED`)

When building the fair-share tree in `handle_get_fairshare_tree`, Hexaqueue keeps trust-tier pools separate so user-contributed hardware and team capacity are accounted fairly:

| Worker / Job Pool | Tree Placement | Fair-Share Impact |
| :--- | :--- | :--- |
| **`PERSONAL`** | Excluded (skipped) | **0 cost** — using your own personal hardware does not penalize your fair share. |
| **`TEAM`** | `root -> team:<id> -> team:<id>:<owner>` | Scoped under `team:<id>` — usage competes against members of the same team. |
| **`SHARED`** | `root -> <owner>` | Counts against the global `root` tree. Any job that spills over from personal/team capacity onto shared workers naturally counts against `SHARED`. |

Pool classification checks the job's `trust_tier:` tag (falling back to `job.trust_tier`) and `team:` tag (falling back to `job.team_id`).
