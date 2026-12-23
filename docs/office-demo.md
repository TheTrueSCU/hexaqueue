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

## Chapter 1 — Morning Prep (`bob`)

> **Surface flow**: `CLI → Dashboard` · [test_office_ch1_morning_prep.py](https://github.com/TheTrueSCU/hexaqueue/blob/main/tests/e2e/test_office_ch1_morning_prep.py)

Bob verifies baseline cluster nodes, live-joins `fe-pool-01`, watches **Active Nodes & Topology** update, and checks the quarantined bundle from last night's backend run.

<video controls autoplay loop muted playsinline width="100%" style="border-radius: 8px; box-shadow: 0 10px 30px rgba(0,0,0,0.4);">
  <source src="assets/demos/hexaqueue-office-ch1-morning-prep.webm" type="video/webm">
  <track label="English" kind="subtitles" srclang="en" src="assets/demos/hexaqueue-office-ch1-morning-prep.vtt" default>
</video>

---

## Chapter 2 — Dev Work & Trust Tiers (`frank` & `grace`)

> **Surface flow**: `Dashboard ↔ CLI` · [test_office_ch2_dev_work.py](https://github.com/TheTrueSCU/hexaqueue/blob/main/tests/e2e/test_office_ch2_dev_work.py)

Frank logs into the Dashboard (no access to admin **Active Nodes & Topology**), checks **Profile** (no CLI session), hits an auth error on the CLI, runs `hq auth login` so his session appears in **Profile**, attaches `frank-laptop` (`PERSONAL`, `0` fair-share cost), and runs a frontend build while Grace submits backend work.

<video controls autoplay loop muted playsinline width="100%" style="border-radius: 8px; box-shadow: 0 10px 30px rgba(0,0,0,0.4);">
  <source src="assets/demos/hexaqueue-office-ch2-dev-work.webm" type="video/webm">
  <track label="English" kind="subtitles" srclang="en" src="assets/demos/hexaqueue-office-ch2-dev-work.vtt" default>
</video>

---

## Chapter 3 — Team Lead Triage (`dave` & `eve`)

> **Surface flow**: `Dashboard → CLI` · [test_office_ch3_lead_triage.py](https://github.com/TheTrueSCU/hexaqueue/blob/main/tests/e2e/test_office_ch3_lead_triage.py)

Dave (`lead` on `frontend`) checks **History Explorer**, confirms `frontend`-only CLI scope, cancels a noisy frontend preview job, and gets `403` when trying to inspect `backend`. Eve (`lead` on `backend`) confirms `backend`-only CLI scope and is denied access to `frontend`.

<video controls autoplay loop muted playsinline width="100%" style="border-radius: 8px; box-shadow: 0 10px 30px rgba(0,0,0,0.4);">
  <source src="assets/demos/hexaqueue-office-ch3-lead-triage.webm" type="video/webm">
  <track label="English" kind="subtitles" srclang="en" src="assets/demos/hexaqueue-office-ch3-lead-triage.vtt" default>
</video>

---

## Chapter 4 — Cross-Team Balancing (`alice`)

> **Surface flow**: `Dashboard ↔ CLI` · [test_office_ch4_cross_team.py](https://github.com/TheTrueSCU/hexaqueue/blob/main/tests/e2e/test_office_ch4_cross_team.py)

Alice uses her M:N `lead` memberships to inspect both `frontend` and `backend` in **Operator Profile**, CLI (`hq team list` / `hq team show`), and the Dashboard **Teams & Memberships** tab.

<video controls autoplay loop muted playsinline width="100%" style="border-radius: 8px; box-shadow: 0 10px 30px rgba(0,0,0,0.4);">
  <source src="assets/demos/hexaqueue-office-ch4-cross-team.webm" type="video/webm">
  <track label="English" kind="subtitles" srclang="en" src="assets/demos/hexaqueue-office-ch4-cross-team.vtt" default>
</video>

---

## Chapter 5 — Budget & Flow Audit (`carol`)

> **Surface flow**: `Dashboard → CLI` · [test_office_ch5_finops_audit.py](https://github.com/TheTrueSCU/hexaqueue/blob/main/tests/e2e/test_office_ch5_finops_audit.py)

Carol performs a read-only sweep across **History Explorer** (Gantt timeline & Flow Metrics), confirms **Create Team** is hidden, reads `/v1/budget/strategy`, and is denied `hq team create` via CLI.

<video controls autoplay loop muted playsinline width="100%" style="border-radius: 8px; box-shadow: 0 10px 30px rgba(0,0,0,0.4);">
  <source src="assets/demos/hexaqueue-office-ch5-finops-audit.webm" type="video/webm">
  <track label="English" kind="subtitles" srclang="en" src="assets/demos/hexaqueue-office-ch5-finops-audit.vtt" default>
</video>

---

## Chapter 6 — End-of-Day Wind-Down (`bob` & `frank`)

> **Surface flow**: `CLI → Dashboard` · [test_office_ch6_wind_down.py](https://github.com/TheTrueSCU/hexaqueue/blob/main/tests/e2e/test_office_ch6_wind_down.py)

Frank disconnects `frank-laptop` for the evening. Bob confirms the cluster is healthy and idle via CLI (`hq nodes` and `hq stat`) and Dashboard **Active Nodes & Topology**.

<video controls autoplay loop muted playsinline width="100%" style="border-radius: 8px; box-shadow: 0 10px 30px rgba(0,0,0,0.4);">
  <source src="assets/demos/hexaqueue-office-ch6-wind-down.webm" type="video/webm">
  <track label="English" kind="subtitles" srclang="en" src="assets/demos/hexaqueue-office-ch6-wind-down.vtt" default>
</video>

---

## Summary — Cross-Surface & RBAC Matrix

All six chapters run hermetically against the shared `office_stack` fixture and `AsyncWorkerPool`/`ThreadedWorkerPool` helpers, verifying real HTTP auth, SQLite persistence, RBAC boundaries, and synchronized CLI + Dashboard state.

| Chapter | Lead Persona | Primary Flow | Key Features Verified |
|---|---|---|---|
| 1. Morning Prep | `bob` (`admin`) | `CLI → Dashboard` | Baseline `hq nodes`, live-join `fe-pool-01`, `QUARANTINED` bundle |
| 2. Dev Work | `frank`, `grace` (`user`) | `Dashboard ↔ CLI` | Admin tab denied, empty Profile → `hq auth login` → live CLI session, `PERSONAL` join, FE/BE runs |
| 3. Team Lead Triage | `dave`, `eve` (`team_lead`) | `Dashboard → CLI` | Per-team CLI scoping, `403` cross-team denial, cancel preview run |
| 4. Cross-Team Balancing | `alice` (M:N `team_lead`) | `Dashboard ↔ CLI` | Dual-team `lead` parity across Profile, CLI, and **Teams & Memberships** |
| 5. Budget & Flow Audit | `carol` (`finops`) | `Dashboard → CLI` | Gantt, flow metrics, `/v1/budget/strategy`, read-only mutation denial |
| 6. End-of-Day Wind-Down | `bob`, `frank` | `CLI → Dashboard` | `frank-laptop` disconnect, idle `hq nodes` & `hq stat` checks |
