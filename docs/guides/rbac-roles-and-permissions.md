# Hexaqueue RBAC Roles, Permissions & Authorization Matrix

> **Authoritative Reference**: Complete specification of Hexaqueue's permission-driven RBAC, ReBAC (OpenFGA), and Policy-as-Code (OPA) model ([`#181`](https://github.com/TheTrueSCU/hexaqueue/issues/181)), covering `Role(IntFlag)` bitmask hierarchy, dot-notation permissions, scoped bot/API tokens, `csp.inspect_native` DTO redaction, and the mapping across all **31 CQRS Commands**, **26 CQRS Queries**, REST endpoints, CLI commands, and Dashboard views.

---

## 1. Roles & Hierarchy (`Role(IntFlag)` Bitmask)

Hexaqueue encodes the fixed human role set as a `Role(IntFlag)` bitmask on `AuthzContext` (`hexaqueue_core.domain.rbac`), compiled via bitwise OR (`|`) with explicit implication rules so higher-tier roles automatically inherit lower-tier capabilities and can step down via the Dashboard **"Viewing as"** selector, the root CLI `hq --role <role> <subcmd>` flag (or `HEXAQUEUE_ACTIVE_ROLE`), or `hq auth whoami --role <role>`.

### 1.1 Human / Interactive Roles

| Role | `Role(IntFlag)` Bit | Implies | Fidelity | Summary |
|---|---|---|---|---|
| `guest` | `0` (`Role.NONE`) | `—` | Normalized | Minimal unauthenticated/unassigned fallback; no cluster/run visibility. |
| `viewer` | `1 << 0` | `—` | **Normalized** | Stakeholder read-only view of campaign/run progress, ETAs, and queue stats; no logs, collateral, submission, or node internals. |
| `user` | `1 << 1` | `viewer` | **Normalized** | Standard submitter: submit runs/suites, manage/cancel/hold/release/exec **own** jobs, manage **own** collateral & notification prefs, read **own** logs. |
| `team_lead` | `1 << 2` | `user \| viewer` | **Normalized** | Project/tenant owner: manage project quotas/fair-share, member seats, and cancel/hold/release/rewind/logs/collateral scoped to `project_id` / `tenant_id`. |
| `finops` | `1 << 3` | `viewer` | **Normalized** | Cost & budget analyst: read-only `/v1/budget/*`, tenant balances, waste analytics, cluster health/metrics/fair-share; zero job or infra mutation rights. |
| `auditor` | `1 << 4` | `viewer` | **Native CSP** | Read-only compliance & residency inspector: `csp.inspect_native`, `audit.read`, `notifications.read`, DLQ, cluster settings (masked), scaling, logs; zero mutation rights. |
| `operator` | `1 << 5` | `user \| viewer` | **Native CSP** | Cluster/infra operator: node registration/cordon/drain/reconcile, intake pause/resume, bastion/PTY diagnostics, collateral quarantine/eviction/GC, cancel/manage any job/run. |
| `admin` | `1 << 6` | `operator \| team_lead \| finops \| auditor \| user \| viewer` | **Native CSP** | Full cluster control: cluster/notification settings write, `PERMANENT` collateral delete, RBAC & bot token admin, circuit breaker & pool ceiling overrides, cross-tenant purge. |

### 1.2 Non-Human / Workload & Service Identities

| Identity Type | Mechanism | Scope / Constraints |
|---|---|---|
| **Scoped Bot / CI Token** (`hxq_api_tokens`) | `X-Hexaqueue-Token: hxq_<prefix>.<secret>` | Bound to explicit `permissions` subset, `allowed_queues`, `allowed_templates`, `max_concurrency`, and `expires_at` (TTL). Replaces broad cluster-wide `ci` grants. |
| **Worker Node** (`SpiffeRole.WORKER`) | SPIFFE SVID / Worker mTLS | Node register/heartbeat, worker pool lease/report, log upload URL/complete, collateral read/checksum/download. |
| **Controller / Scheduler** (`SpiffeRole.SERVER`) | Internal / SPIFFE SVID | Budget reserve/settle-segment/release/settle. |

---

## 2. Inspecting Roles & Permissions (CLI & Dashboard)

- **CLI (`hq auth whoami`)**:
  - `hq auth whoami --permissions` (`-p`) — prints assigned/effective roles, `role_mask`, and all granted dot-notation permissions.
  - `hq auth whoami --role <role> --json` — previews the stepped-down `role_mask` and effective permissions for a given role in JSON.
  - `hq --role <role> <subcmd>` (or `HEXAQUEUE_ACTIVE_ROLE`) — forwards `X-Hexaqueue-Active-Role` on outbound controller/collateral requests for any CLI subcommand (alongside `X-Hexaqueue-Token` for `hxq_...` context tokens).
- **REST API**:
  - `GET /v1/auth/whoami` (supports `X-Hexaqueue-Active-Role` step-down and `X-Hexaqueue-Token` bot tokens).
  - `GET /dashboard/auth/me` (returns `roles`, `effective_roles`, `role_mask`, and `permissions`).
- **Dashboard UI**:
  - Header **"Viewing as"** dropdown switches active role (bounded by the principal's `role_mask`).
  - Header **"Show CSP Details"** toggle (visible to `csp.inspect_native` holders) opts into raw cloud IDs/subnets/unblended billing.
  - **Profile** modal displays **Effective Permissions** alongside GitHub identity linking and password rotation.

---

## 3. Canonical Permission Catalog

### 3.1 Runs, Jobs & Interactive Execution (`runs.*`, `suites.*`, `jobs.*`, `scheduler.*`)
| Permission | Description |
|---|---|
| `runs.read.own` | List/inspect own runs & status |
| `runs.read.project` | List/inspect runs in assigned `project_id`/`tenant_id` |
| `runs.read.any` | List/inspect all runs across cluster (normalized) |
| `runs.submit` | Submit new runs (`POST /v1/runs`) |
| `suites.submit` | Submit multi-run suites (`POST /v1/suites`) |
| `jobs.read.own` | List/inspect/explain own jobs |
| `jobs.read.project` | List/inspect/explain jobs in assigned project |
| `jobs.read.any` | List/inspect/explain any job across cluster |
| `jobs.submit` | Submit jobs / runs / suites |
| `jobs.manage.own` | Hold/release own jobs |
| `jobs.manage.project` | Hold/release/reprioritize jobs in assigned project |
| `jobs.manage.any` | Hold/release/priority-bump any job across cluster |
| `jobs.cancel.own` | Cancel/rewind own jobs, runs, and groups |
| `jobs.cancel.project` | Cancel/rewind jobs/runs/groups in assigned project |
| `jobs.cancel.any` | Cancel/rewind any job/run/group across cluster |
| `jobs.exec.own` | Create interactive PTY session on own job (OPA-gated) |
| `jobs.exec.any` | Create interactive PTY session on any job (OPA-gated) |
| `scheduler.simulate` | Simulate job placement (`POST /v1/scheduler/simulate-placement`) |

### 3.2 Logs & Audit (`logs.*`, `audit.*`)
| Permission | Description |
|---|---|
| `logs.read.own` | Read/stream/download logs for own jobs |
| `logs.read.project` | Read/stream/download logs in assigned project |
| `logs.read.any` | Read/stream/download logs for any job |
| `logs.upload` | Request log upload URL & notify completion (Worker) |
| `audit.read` | Read audit ledger, DLQ, data-residency provenance, masked settings |

### 3.3 Collateral & CAS Storage (`collateral.*`)
| Permission | Description |
|---|---|
| `collateral.read.own` | List/inspect/download own collateral bundles |
| `collateral.read.project` | List/inspect/download project-shared collateral |
| `collateral.read.any` | List/inspect/download any collateral & worker cache state |
| `collateral.write` | Register/upload/stage `TEMPORARY` collateral |
| `collateral.write.permanent` | Register `PERMANENT` or global collateral |
| `collateral.pin` | Pin/unpin collateral (own/project/any per scope) |
| `collateral.promote` | Promote `TEMPORARY` → `PERMANENT` (OPA-gated) |
| `collateral.delete.own` | Delete own unused `TEMPORARY` collateral |
| `collateral.delete.any` | Delete any `TEMPORARY` or `PERMANENT` collateral |
| `collateral.purge.own` | Purge own unused `TEMPORARY` collateral |
| `collateral.purge.any` | Purge unused `TEMPORARY` collateral across all owners |
| `collateral.gc.read` | Read Collateral GC config & drift status |
| `collateral.gc.run` | Trigger expired collateral eviction |
| `collateral.gc.write` | Update Collateral GC configuration |

### 3.4 Nodes, Topology & CSP Inspection (`nodes.*`, `csp.*`, `cluster.*`)
| Permission | Description |
|---|---|
| `nodes.read` | View normalized node summaries & queue stats |
| `nodes.register` | Register/heartbeat worker nodes |
| `nodes.drain` | Cordon/drain/quarantine/deregister nodes (OPA-gated) |
| `nodes.reconcile` | Trigger capacity reconciliation |
| `nodes.ssh` | Create bastion SSH session (`POST /v1/nodes/{id}/ssh`, OPA-gated) |
| `csp.inspect_native` | View native CSP IDs (OCID/ARN, AD, subnet, private IP, trip reasons, unblended billing) |
| `cluster.topology.read` | View multi-pool topology & simplified circuit health |
| `cluster.health.read` | Read cluster health & metrics |
| `cluster.intake.write` | Pause/resume cluster intake |
| `cluster.circuit_breaker.write` | Reset or force-trip pool circuit breakers |
| `cluster.pool_ceiling.write` | Override live max pool size / force scale |
| `cluster.settings.read` | Read masked cluster settings |
| `cluster.settings.write` | Update/delete cluster settings |

### 3.5 Budget, Fair-Share & FinOps (`billing.*`, `fairshare.*`)
| Permission | Description |
|---|---|
| `billing.view` | Read `/v1/budget/report`, tenant balances, waste analytics, budget strategy |
| `billing.view.own` | Read own tenant/project balance & scoped budget report |
| `billing.strategy.write` | Update budget pacing strategy (`PUT /v1/budget/strategy`) |
| `billing.ledger.write` | Reserve/settle/release budget segments (Controller/Admin) |
| `fairshare.read.own` | View own project fair-share tree & quota |
| `fairshare.read.any` | View full cluster fair-share tree |
| `fairshare.write.project` | Manage project quota & fair-share allocations |
| `fairshare.write.any` | Manage cluster-wide fair-share allocations |

### 3.6 Notifications, RBAC Admin & Operations (`notifications.*`, `rbac.*`, `operations.*`)
| Permission | Description |
|---|---|
| `notifications.prefs.read` | Read own notification preferences (masked) |
| `notifications.prefs.write` | Update own notification preferences (`mine`/`project`) |
| `notifications.prefs.write_all` | Update notification preferences with `all` scope |
| `notifications.read` | View masked cluster notification routing settings |
| `notifications.write` | Modify cluster notification settings & send test alerts |
| `rbac.principals.manage` | Create/update/delete RBAC principals & role assignments |
| `rbac.tokens.own` | Issue/revoke own scoped bot/API tokens |
| `rbac.tokens.any` | Issue/revoke any principal's scoped bot/API tokens |
| `operations.read` | Poll async operation status |
| `operations.cancel` | Cancel in-flight async operation |

---

## 4. Role → Permission Matrix

*(Legend: `✓` = direct grant, `↳` = inherited via role hierarchy, `S` = scoped to `project_id`/`tenant_id` via OpenFGA, `—` = denied)*

| Permission | `guest` | `viewer` | `user` | `team_lead` | `finops` | `auditor` | `operator` | `admin` |
|---|---|---|---|---|---|---|---|---|
| `runs.read.own` | — | — | ✓ | ↳ | — | — | ↳ | ↳ |
| `runs.read.project` | — | — | — | ✓ (S) | — | — | — | ↳ |
| `runs.read.any` | — | ✓ | ↳ | ↳ | ✓ | ✓ | ✓ | ✓ |
| `runs.submit` / `suites.submit` / `jobs.submit` | — | — | ✓ | ↳ | — | — | ↳ | ↳ |
| `jobs.read.own` | — | — | ✓ | ↳ | — | — | ↳ | ↳ |
| `jobs.read.project` | — | — | — | ✓ (S) | — | — | — | ↳ |
| `jobs.read.any` | — | — | — | — | — | ✓ | ✓ | ✓ |
| `jobs.manage.own` / `jobs.cancel.own` | — | — | ✓ | ↳ | — | — | ↳ | ↳ |
| `jobs.manage.project` / `jobs.cancel.project` | — | — | — | ✓ (S) | — | — | — | ↳ |
| `jobs.manage.any` / `jobs.cancel.any` | — | — | — | — | — | — | ✓ | ✓ |
| `jobs.exec.own` | — | — | ✓ | ↳ | — | — | ↳ | ↳ |
| `jobs.exec.any` | — | — | — | — | — | — | ✓ | ✓ |
| `scheduler.simulate` | — | — | — | ✓ | — | — | ✓ | ✓ |
| `logs.read.own` | — | — | ✓ | ↳ | — | — | ↳ | ↳ |
| `logs.read.project` | — | — | — | ✓ (S) | — | — | — | ↳ |
| `logs.read.any` | — | — | — | — | — | ✓ | ✓ | ✓ |
| `audit.read` | — | — | — | — | — | ✓ | — | ✓ |
| `collateral.read.own` / `write` / `pin` / `delete.own` / `purge.own` | — | — | ✓ | ↳ | — | — | ↳ | ↳ |
| `collateral.read.project` | — | — | — | ✓ (S) | — | — | — | ↳ |
| `collateral.read.any` / `gc.read` | — | — | — | — | — | ✓ | ✓ | ✓ |
| `collateral.write.permanent` / `promote` / `purge.any` / `gc.run` / `gc.write` | — | — | — | — | — | — | ✓ | ✓ |
| `collateral.delete.any` *(incl. `PERMANENT`)* | — | — | — | — | — | — | — | ✓ |
| `nodes.read` | — | — | ✓ | ↳ | — | ✓ | ✓ | ✓ |
| `nodes.register` / `nodes.drain` / `nodes.reconcile` / `nodes.ssh` | — | — | — | — | — | — | ✓ | ✓ |
| `csp.inspect_native` | — | — | — | — | — | ✓ | ✓ | ✓ |
| `cluster.topology.read` | — | — | — | — | — | ✓ | ✓ | ✓ |
| `cluster.health.read` | — | — | — | — | ✓ | ✓ | ✓ | ✓ |
| `cluster.intake.write` | — | — | — | — | — | — | ✓ | ✓ |
| `cluster.circuit_breaker.write` / `cluster.pool_ceiling.write` | — | — | — | — | — | — | — | ✓ |
| `cluster.settings.read` | — | — | — | — | — | ✓ | ✓ | ✓ |
| `cluster.settings.write` | — | — | — | — | — | — | — | ✓ |
| `billing.view.own` / `fairshare.read.own` | — | — | — | ✓ (S) | ↳ | ↳ | — | ↳ |
| `billing.view` / `fairshare.read.any` | — | — | — | — | ✓ | ✓ | ✓ *(fairshare)* | ✓ |
| `billing.strategy.write` / `billing.ledger.write` | — | — | — | — | — | — | — | ✓ |
| `fairshare.write.project` | — | — | — | ✓ (S) | — | — | — | ↳ |
| `fairshare.write.any` | — | — | — | — | — | — | — | ✓ |
| `notifications.prefs.read` / `notifications.prefs.write` | — | — | ✓ | ↳ | ✓ | ✓ | ↳ | ↳ |
| `notifications.prefs.write_all` | — | — | — | — | — | — | ✓ | ✓ |
| `notifications.read` | — | — | — | — | — | ✓ | ✓ | ✓ |
| `notifications.write` | — | — | — | — | — | — | — | ✓ |
| `rbac.tokens.own` | — | — | ✓ | ↳ | — | — | ↳ | ↳ |
| `rbac.tokens.any` / `rbac.principals.manage` | — | — | — | — | — | — | — | ✓ |

---

## 5. Complete CQRS Command, Query & Endpoint Mapping

### 5.1 CQRS Commands (31)

| # | CQRS Command | REST Endpoint | CLI | Required Permission(s) |
|---|---|---|---|---|
| 1 | `SubmitRunCommand` | `POST /v1/runs` | `hq submit` / `hq run submit` | `runs.submit` (or `jobs.submit` + Bot queue/template check) |
| 2 | `SubmitSuiteCommand` | `POST /v1/suites` | `hq suite run` | `suites.submit` |
| 3 | `CancelRunCommand` | `POST /v1/runs/{run_id}/cancel` | `hq run cancel` | `jobs.cancel.own` (owner) / `jobs.cancel.project` / `jobs.cancel.any` |
| 4 | `CancelGroupCommand` | `POST /v1/runs/{run_id}/groups/{path}/cancel` | `hq run cancel --group` | `jobs.cancel.own` (owner) / `jobs.cancel.project` / `jobs.cancel.any` |
| 5 | `RewindRunCommand` | `POST /v1/runs/{run_id}/rewind` | `—` | `jobs.cancel.own` (owner) / `jobs.cancel.project` / `jobs.cancel.any` |
| 6 | `HoldJobCommand` | `POST /v1/jobs/{job_id}/hold` | `hq hold` | `jobs.manage.own` (owner) / `jobs.manage.project` / `jobs.manage.any` |
| 7 | `ReleaseJobCommand` | `POST /v1/jobs/{job_id}/release` | `hq release` | `jobs.manage.own` (owner) / `jobs.manage.project` / `jobs.manage.any` |
| 8 | `CancelJobCommand` | `POST /v1/jobs/{job_id}/cancel` | `hq cancel` | `jobs.cancel.own` (owner) / `jobs.cancel.project` / `jobs.cancel.any` |
| 9 | `RegisterCollateralCommand` | `POST /v1/collateral/upload` (+ `/stage`) | `hq collateral push` / `stage` | `collateral.write` (`collateral.write.permanent` if `PERMANENT`) |
| 10 | `PinCollateralCommand` | `POST /v1/collateral/{id}/pin` | `hq collateral pin` | `collateral.pin` |
| 11 | `UnpinCollateralCommand` | `POST /v1/collateral/{id}/unpin` | `hq collateral unpin` | `collateral.pin` |
| 12 | `PromoteCollateralCommand` | `POST /v1/collateral/{id}/promote` | `hq collateral promote` | `collateral.promote` (OPA-gated) |
| 13 | `DeleteCollateralCommand` | `DELETE /v1/collateral/{id}` | `hq collateral delete` | `collateral.delete.own` (`TEMPORARY`, owner) or `collateral.delete.any` (`PERMANENT`/any) |
| 14 | `PurgeUnusedCollateralCommand` | `POST /v1/collateral/purge-unused` | `hq collateral purge-unused` | `collateral.purge.own` (self) or `collateral.purge.any` |
| 15 | `EvictExpiredCollateralCommand` | `POST /v1/collateral/evict` | `hq collateral evict` | `collateral.gc.run` |
| 16 | `UpdateCollateralGcConfigCommand` | `PUT /v1/collateral/gc` | `hq collateral gc-config` | `collateral.gc.write` |
| 17 | `RegisterNodeCommand` | `POST /v1/nodes/register` | `—` | `nodes.register` (Worker SVID / Operator / Admin) |
| 18 | `HeartbeatNodeCommand` | `POST /v1/nodes/heartbeat` | `—` | `nodes.register` (Worker SVID / Operator / Admin) |
| 19 | `CreatePtySessionCommand` | `POST /v1/jobs/{job_id}/pty` | `hq exec` / `hq attach` | `jobs.exec.own` (owner, OPA-gated) or `jobs.exec.any` |
| 20 | `CreateBastionSessionCommand` | `POST /v1/nodes/{node_id}/ssh` | `hq node ssh` | `nodes.ssh` + `csp.inspect_native` (OPA bastion policy) |
| 21 | `ReserveBudgetCommand` | `POST /v1/budget/reserve` | `—` | `billing.ledger.write` (Controller SVID / Admin) |
| 22 | `SettleSegmentCommand` | `POST /v1/budget/settle-segment` | `—` | `billing.ledger.write` (Controller SVID / Admin) |
| 23 | `ReleaseBudgetCommand` | `POST /v1/budget/release` | `—` | `billing.ledger.write` (Controller SVID / Admin) |
| 24 | `SettleBudgetCommand` | `POST /v1/budget/settle` | `—` | `billing.ledger.write` (Controller SVID / Admin) |
| 25 | `RequestLogUploadUrlCommand` | `POST /v1/jobs/{job_id}/logs/upload-url` | `—` | `logs.upload` (Worker SVID / Admin) |
| 26 | `NotifyLogUploadCompleteCommand` | `POST /v1/jobs/{job_id}/logs/complete` | `—` | `logs.upload` (Worker SVID / Admin) |
| 27 | `ReconcileCapacityCommand` | `POST /v1/cluster/scaling/reconcile` | `—` | `nodes.reconcile` |
| 28 | `SetClusterIntakeCommand` | `POST /v1/cluster/intake` | `hq cluster intake` | `cluster.intake.write` |
| 29 | `UpdateNotificationSettingsCommand` | `PUT /v1/cluster/notifications/settings` | `hq cluster notify set` | `notifications.write` |
| 30 | `UpdateUserNotificationPreferencesCommand` | `PUT /v1/cluster/notifications/preferences` | `hq cluster notify prefs-set` | `notifications.prefs.write` (`mine`/`project`) or `notifications.prefs.write_all` (`all`) |
| 31 | `SendTestNotificationCommand` | `POST /v1/cluster/notifications/test` | `hq cluster notify test` | `notifications.write` |

### 5.2 CQRS Queries (26)

| # | CQRS Query | REST Endpoint | CLI | Required Permission(s) & Projection |
|---|---|---|---|---|
| 1 | `ListRunsQuery` | `GET /v1/runs` | `hq run list` | `runs.read.own` / `runs.read.project` / `runs.read.any`; native CSP stripped unless `csp.inspect_native` |
| 2 | `GetRunStatusQuery` | `GET /v1/runs/{run_id}` | `hq status <run_id>` | `runs.read.own` / `runs.read.project` / `runs.read.any` |
| 3 | `ListJobsQuery` | `GET /v1/jobs` | `hq jobs` / `hq list` / `hq top` | `jobs.read.own` / `jobs.read.project` / `jobs.read.any`; native CSP stripped unless `csp.inspect_native` |
| 4 | `GetJobQuery` | `GET /v1/jobs/{job_id}` | `hq status <job_id>` | `jobs.read.own` / `jobs.read.project` / `jobs.read.any`; native CSP stripped unless `csp.inspect_native` |
| 5 | `ExplainJobQuery` | `GET /v1/jobs/{job_id}/explain` | `hq why` / `hq explain` | `jobs.read.own` / `jobs.read.project` / `jobs.read.any` |
| 6 | `SimulatePlacementQuery` | `POST /v1/scheduler/simulate-placement` | `—` | `scheduler.simulate` |
| 7 | `ListCollateralQuery` | `GET /v1/collateral` | `hq collateral list` | `collateral.read.own` / `collateral.read.project` / `collateral.read.any` |
| 8 | `GetCollateralBundleQuery` | `GET /v1/collateral/{id}` | `hq collateral inspect` | `collateral.read.own` / `collateral.read.project` / `collateral.read.any` |
| 9 | `FindCollateralByChecksumQuery` | `GET /v1/collateral/checksum/{sha256}` | `—` | `collateral.read.own` / `collateral.read.project` / `collateral.read.any` / Worker |
| 10 | `GetCollateralDownloadUrlQuery` | `GET /v1/collateral/{id}/download` | `—` | `collateral.read.own` / `collateral.read.project` / `collateral.read.any` / Worker |
| 11 | `GetCollateralGcConfigQuery` | `GET /v1/collateral/gc` | `hq collateral gc-config` | `collateral.gc.read` |
| 12 | `GetLogsQuery` | `GET /v1/jobs/{job_id}/logs` | `hq logs` | `logs.read.own` / `logs.read.project` / `logs.read.any` *(denied to `viewer`)* |
| 13 | `StreamLogsQuery` | `GET /v1/runs/{run_id}/stream` | `hq logs --follow` | `logs.read.own` / `logs.read.project` / `logs.read.any` |
| 14 | `GetJobLogDownloadUrlQuery` | `GET /v1/jobs/{job_id}/logs/download-url` | `—` | `logs.read.own` / `logs.read.project` / `logs.read.any` |
| 15 | `GetNodesQuery` | `GET /v1/nodes` | `hq nodes` / `hq node list` | `nodes.read`; native CSP stripped unless `csp.inspect_native` |
| 16 | `ListComputeNodesQuery` | `GET /v1/nodes/profiles` | `—` | `nodes.read`; native CSP stripped unless `csp.inspect_native` |
| 17 | `GetQueueStatsQuery` | `GET /v1/stats` | `hq stat` | `runs.read.any` or `runs.read.own` |
| 18 | `GetFairShareTreeQuery` | `GET /v1/fairshare` | `hq fairshare` / `hq quota` | `fairshare.read.own` (project) / `fairshare.read.any` |
| 19 | `GetDeadLetterQueueQuery` | `GET /v1/dlq` | `—` | `audit.read` |
| 20 | `GetClusterMetricsQuery` | `GET /v1/cluster/metrics` | `—` | `cluster.health.read` |
| 21 | `GetClusterScalingQuery` | `GET /v1/cluster/scaling` | `hq cluster status` | `cluster.topology.read`; native pool IDs stripped unless `csp.inspect_native` |
| 22 | `GetNotificationSettingsQuery` | `GET /v1/cluster/notifications/settings` | `hq cluster notify status` | `notifications.read` (masked secrets) |
| 23 | `GetUserNotificationPreferencesQuery` | `GET /v1/cluster/notifications/preferences` | `hq cluster notify prefs-show` | `notifications.prefs.read` (self) / `rbac.principals.manage` (any) |
| 24 | `GetTenantBalanceQuery` | `GET /v1/budget/tenants/{tenant_id}` | `—` | `billing.view.own` (own tenant) / `billing.view` |
| 25 | `GetClusterHealthQuery` | `GET /v1/cluster/health` | `hq cluster status` | `cluster.health.read` |
| 26 | `GetBudgetReportQuery` | `GET /v1/budget/report` | `—` | `billing.view.own` (scoped) / `billing.view` |

### 5.3 Non-CQRS Direct Endpoints
- `GET /v1/auth/whoami` → Authenticated caller's roles, `role_mask`, and granted permissions
- `GET /v1/budget/strategy` → `billing.view` | `PUT /v1/budget/strategy` → `billing.strategy.write`
- `GET /v1/cluster/settings` & `/{namespace}` → `cluster.settings.read` | `PUT/DELETE /v1/cluster/settings/{namespace}` → `cluster.settings.write`
- `POST /v1/worker/*` & `GET /v1/worker/stats` → Worker SVID (`SpiffeRole.WORKER`)
- `GET /dashboard/auth/me` → Authenticated caller's roles, `effective_roles`, `role_mask`, and `permissions`
- `GET/POST/DELETE /dashboard/auth/tokens*` → `rbac.tokens.own` / `rbac.tokens.any`
- `GET /dashboard/auth/audit` → `audit.read`
- `GET/POST/DELETE /dashboard/auth/principals*` → `rbac.principals.manage`
