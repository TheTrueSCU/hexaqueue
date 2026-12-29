# Hexaqueue

> **Cloud-Agnostic HPC Batch Scheduler and Distributed Job Orchestrator for Python 3.12+.**

[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![Architecture](https://img.shields.io/badge/architecture-hexagonal-emerald.svg)](architecture.md)
[![Built with Hexastack](https://img.shields.io/badge/built%20with-hexastack-blueviolet.svg)](https://github.com/TheTrueSCU/hexastack)

---

## 🌟 Why Hexaqueue?

Modern HPC batch scheduling and distributed ML pipeline orchestration require high performance, zero cross-job contamination, multi-cloud flexibility, and a seamless developer loop. Built on [**Hexastack**](https://github.com/TheTrueSCU/hexastack) (Hexagonal Architecture & CQRS for Python), **Hexaqueue** solves this by establishing strict hexagonal architectural boundaries, native cloud-deference, and a $0 cloud spend developer experience:

```mermaid
graph TD
    subgraph DrivingAdapters ["Driving Adapters (Inbound / Control)"]
        CLI["hexaqueue-cli (hq Typer CLI)"]
        DASH["hexaqueue-dashboard (Web UI)"]
        GH["hexaqueue-github-runner (GitHub Actions JIT)"]
        GL["hexaqueue-gitlab-runner (GitLab CI/CD)"]
    end

    subgraph Hexagon ["Hexagonal Core"]
        SCHED["JobQueuePort & SchedulerControllerPort"]
        DAG["JobDagEngine & State Machine Rollup"]
        STORAGE_PORT["StorageVolumePort & PresignedStoragePort"]
        RUNTIME_PORT["ExecutionRuntimePort"]
    end

    subgraph DrivenAdapters ["Driven Adapters (Outbound / Compute & Infrastructure)"]
        WORKER["hexaqueue-worker (Local Subprocess & Containers)"]
        COLLATERAL["hexaqueue-collateral (Presigned S3/GCS/Blob Staging)"]
        SCANNER["hexaqueue-scanner (ClamAV & YARA Security Scan)"]
        MONITOR["hexaqueue-monitor (Heartbeat & Resource Metrics)"]
        KUEUE["hexaqueue-kueue (Kubernetes Kueue & Batch v1)"]
        WF["hexaqueue-workflow (Distributed Hexaflow Engine & Artifact Staging)"]
    end

    CLI --> SCHED
    DASH --> SCHED
    GH --> SCHED
    GL --> SCHED

    SCHED --> DAG
    DAG --> STORAGE_PORT
    DAG --> RUNTIME_PORT

    RUNTIME_PORT --> WORKER
    RUNTIME_PORT --> KUEUE
    RUNTIME_PORT --> WF
    STORAGE_PORT --> COLLATERAL
    STORAGE_PORT --> SCANNER
    SCHED --> MONITOR
```

---

## 🚀 Quickstart: Local Developer Loop

Execute multi-stage DAG compute pipelines locally with zero cloud configuration:

```bash
# 1. Submit and watch a pipeline
uv run hq run submit examples/data-pipeline/pipelines/etl_workflow.yaml --watch

# 2. Check execution status
uv run hq status demo-etl-run

# 3. Inspect task execution logs
uv run hq logs stage1-extract

# 4. Inspect job and worker lifecycle flow metrics
uv run hq cluster metrics --window 24h
```

---

## 🖥️ Operator Console (`hexaqueue-dashboard`)

The FastAPI + NiceGUI operator console provides:
- **Responsive Mobile & Desktop Layouts** with opt-in PWA installation (`HEXAQUEUE_PWA_*`).
- **History Explorer** featuring paginated Jobs/Runs views, interactive **Timeline / Gantt** chart, and **Flow Metrics** (queue wait & execution latency percentiles, active-job stacked bars, terminal outcome breakdown, and admin-only worker lifetimes).
- **Collateral & Quarantine**, **Active Nodes & Multi-Pool Topology**, **Fair-Share & Quotas**, and live streaming logs with WCAG 2.1 AA verification.

---

## 🏗️ Server Topologies & Deployment Patterns

Hexaqueue features modular operational roles and granular interface toggles, allowing operators to deploy purpose-built nodes with zero configuration drift:
- [**Environment & Configuration Reference**](guides/environment-and-configuration.md): Precedence hierarchy, plane secrets isolation, control-plane vs compute-plane variables, and complete `.env.example` mapping.
- [**OCI Always-Free Tier Production Runbook**](guides/oci-deployment-guide.md): Provisioning, hardening, systemd automation (`hexaqueue.service` and `hexaqueue-worker.service`), and Object Storage CAS for Ampere A1 ARM64 infrastructure.
- [**Workload Submission & Execution Guide**](guides/workload-submission.md): Hands-on workflows for `pytest-hexaqueue` test slicing, `hexaqual mutate run --cluster hexaqueue` mutation offloading, and custom JobSpec DAG submission.
- [**Quickstart: 5-Minute Local Cluster**](tutorials/00-quickstart-local-cluster.md): Zero-cloud-spend local deployment and first DAG run.
- [**Server Topologies & Configuration Guide**](guides/server-topologies.md): Full visual architecture diagrams, interface matrices, TOML schemas, and mix-and-match CLI commands for public ingress gateways, private worker coordinators, FinOps analytics engines, and sandboxed AI coding assistant (MCP) nodes.
- [**GitHub Actions Dynamic Runner Autoscaler Guide**](guides/github-actions-runner.md): High-performance self-hosted runner autoscaler with single-job isolation, JIT token minting, and dynamic hardware claims.
- [**Distributed Pytest Execution & Slicing Guide**](guides/pytest-distributed-execution.md): Distributed test execution, intelligent test suite slicing, and multi-cloud free-tier bursting with `pytest-hexaqueue` (used in place of or alongside `pytest-xdist`).
- [**Authentication & Secrets Governance Guide**](guides/authentication-and-secrets.md): Plane separation (control-plane vs compute-plane), multi-tier credential resolution hierarchy, local `.env` and `.env.local` discovery, and keyless GitHub Actions OIDC Workload Identity Federation (WIF).
- [**RBAC Roles, Permissions & Authorization Matrix**](guides/rbac-roles-and-permissions.md): Canonical `Role(IntFlag)` bitmask hierarchy, 54 dot-notation permissions, scoped bot/API tokens, `csp.inspect_native` DTO redaction, and full CQRS/API/CLI/Dashboard mapping.

---

## 🌐 Hexa Ecosystem

- [**Ecosystem Architecture**](ecosystem.md) — Canonical Four Pillars topology across `hexastack`, `hexaqueue`, `hexaflow`, and `hexaqual`.
- [**hexastack**](https://github.com/TheTrueSCU/hexastack) — Core hexagonal architecture, CQRS, auth, events, FastAPI, and NiceGUI foundations powering Hexaqueue.
- [**hexaflow**](https://github.com/TheTrueSCU/hexaflow) — Zero-daemon in-process workflow DAG engine integrated via `hexaqueue-workflow`.
- [**hexaqual**](https://github.com/TheTrueSCU/hexaqual) — Quality gates, mutation offloading, E2E duration caches, and scheduled audit/triage workflows.
