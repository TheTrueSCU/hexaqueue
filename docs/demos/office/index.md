# A Day in the Office: Split-View Demo Series

> A chapter-by-chapter walkthrough following a small software engineering company through one workday on Hexaqueue. Every clip is recorded against a live 2-process stack (`hexaqueue-server` + `hexaqueue-dashboard` + SQLite + in-process `WorkerAgent` pool) using `SplitViewNarrator` with `RECORD_DEMO=1`.

---

## Chapter 0 — Meet the Office

Before the workday starts, here are the **teams**, **people**, **roles**, and **worker pools** seeded by [`tests/e2e/office_seed.py`](https://github.com/TheTrueSCU/hexaqueue/blob/main/tests/e2e/office_seed.py) and mounted via the `office_stack` fixture in [`tests/e2e/conftest.py`](https://github.com/TheTrueSCU/hexaqueue/blob/main/tests/e2e/conftest.py).

### Org Chart & Team Memberships

```mermaid
flowchart TD
    subgraph Global["Global Roles (No Team)"]
        bob["bob — IT / Platform Admin (admin)"]
        carol["carol — PM / Finance Liaison (finops, read-only)"]
    end

    alice["alice — Software Engineering Manager (lead on both teams)"]

    subgraph FE["Team: frontend"]
        dave["dave — Frontend Team Lead (lead)"]
        frank["frank — Frontend Engineer (member)"]
    end

    subgraph BE["Team: backend"]
        eve["eve — Backend Team Lead (lead)"]
        grace["grace — Backend Engineer (member)"]
    end

    alice -->|"lead"| FE
    alice -->|"lead"| BE
    dave -->|"lead"| frank
    eve -->|"lead"| grace
```

### Cast & RBAC Scope

| User | Name & Role | Team Membership | Effective Access |
|---|---|---|---|
| `alice` | **Alice**, software engineering manager | `lead` on `frontend` **and** `backend` | M:N dual-team lead (`Role.TEAM_LEAD` derived); cross-team balancing & fair-share views |
| `bob` | **Bob**, IT / platform admin | *None* | Full cluster admin: nodes, `SHARED` pools, teams, quarantine, maintenance |
| `carol` | **Carol**, PM / finance liaison | *None* | Read-only FinOps: budgets, metrics, Gantt, fair-share trees; zero mutations |
| `dave` | **Dave**, frontend team lead | `lead` on `frontend` | Manage `frontend` seats, `TEAM` workers, scoped cancel/hold/release/rerun |
| `eve` | **Eve**, backend team lead | `lead` on `backend` | Manage `backend` seats, `TEAM` workers, scoped cancel/hold/release/rerun |
| `frank` | **Frank**, frontend engineer | `member` on `frontend` | Submit FE jobs, join `PERSONAL` laptop, spill over to `TEAM` → `SHARED` |
| `grace` | **Grace**, backend engineer | `member` on `backend` | Submit BE jobs, join `PERSONAL` laptop, spill over to `TEAM` → `SHARED` |

### Worker Pool Topology & Trust Tiers

Soft-affinity schedules jobs from most-local to most-shared: **`PERSONAL` → `TEAM` → `SHARED`**.

```mermaid
flowchart LR
    subgraph Personal["PERSONAL (0 fair-share cost)"]
        fl["frank-laptop (owner: frank)"]
        gl["grace-laptop (owner: grace)"]
    end

    subgraph Team["TEAM (charged to team:id)"]
        fep["fe-pool-01 (team: frontend)"]
        bep["be-pool-01 (team: backend)"]
    end

    subgraph Shared["SHARED (charged to root)"]
        cs["cloud-shared-01 (global spillover)"]
    end

    Personal --> Team --> Shared
```

| Worker ID | Trust Tier | Scope | Fair-Share Cost | Resources |
|---|---|---|---|---|
| `frank-laptop` | `PERSONAL` | `owner: frank` | `0` | 2 OCPUs, 4 GB RAM |
| `grace-laptop` | `PERSONAL` | `owner: grace` | `0` | 2 OCPUs, 4 GB RAM |
| `fe-pool-01` | `TEAM` | `team: frontend` | `team:frontend` | 4 OCPUs, 8 GB RAM |
| `be-pool-01` | `TEAM` | `team: backend` | `team:backend` | 4 OCPUs, 8 GB RAM |
| `cloud-shared-01` | `SHARED` | Global | `root` | 8 OCPUs, 16 GB RAM |

### Pre-Seeded Starting State

So the Dashboard is populated on frame 1 (with timestamps relative to `datetime.now(UTC)`):

- **Historical Runs & Jobs**: `fe-design-system-build` (`SUCCEEDED`), `be-api-integration-tests` (`FAILED`), `be-api-integration-tests-rerun` (`SUCCEEDED`), and `fe-bundle-preview-cancelled` (`CANCELLED`).
- **Collateral & Quarantine**: `frontend-dist-bundle.tar.gz` (`APPROVED`) and `suspicious-fixture-dump.tar.gz` (`QUARANTINED`).

---

## Chapters

1. **[Chapter 1 — Morning Prep (`bob`)](01-morning-prep.md)**
2. **[Chapter 2 — Dev Work & Trust Tiers (`frank` & `grace`)](02-dev-work.md)**
3. **[Chapter 3 — Team Lead Triage (`dave` & `eve`)](03-lead-triage.md)**
4. **[Chapter 4 — Cross-Team Balancing (`alice`)](04-cross-team.md)**
5. **[Chapter 5 — Budget & Flow Audit (`carol`)](05-finops-audit.md)**
6. **[Chapter 6 — End-of-Day Wind-Down (`bob` & `frank`)](06-wind-down.md)**
7. **[Summary — Cross-Surface & RBAC Matrix](summary.md)**

---

**Next:** [Chapter 1 — Morning Prep →](01-morning-prep.md)
