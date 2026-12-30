# CHANGELOG

## v0.19.0 (2026-12-29)

### Multi-Cloud GCP Spillover, Durable Audit Governance & Single-Loop Control Plane

* **Track D — Multi-Cloud GCP Spillover & Stack Planning (`#182`, `#314`, `#481`, `#483`–`#489`, `#492`, `#493`)**:
  * Added scale-to-zero GCP Compute Engine MIG OpenTofu module (`deploy/tofu/gcp/`), generalized `worker_bootstrap.sh`, and **ADR-015** cross-cloud architecture (Tailscale mesh, presigned CAS URLs, Spot `STOP` action, default worker port `8001`) (`#483`, `#487`).
  * Added typed `topology/` manifest model, `hq stack plan` CLI (`--diff`, `--diagram [svg|png|mmd]`), and reusable `.github/actions/stack-plan/action.yml` dogfood workflow (`#484`, `#485`).
  * Wired optional GCP spillover governor into `bootstrap.py` (`HEXAQUEUE_GCP_MIG_NAME`), propagated `HEXAQUEUE_WORKER_PROVIDER` into worker labels, and updated `GcpManagedInstanceGroupAdapter.from_credentials()` / `GcpInstancePoolAdapter.from_credentials()` to honor explicit service account JSON/file credentials and log init failures instead of suppressing them (`#486`, `#488`, `#489`).
  * Added `get_csp_icon()` lookup, per-CSP topology bounding boxes, per-CSP provisioning ghosts in both Graphviz and fallback SVG renderers, and universal connection-type edge labels (`mTLS / ADB`, `presigned URL`, `Tailscale mesh`, `Tailscale`) (`#481`, `#492`, `#493`).
* **Track C — Governance, Audit Trail & Control-Plane Reliability (`#234`, `#458`, `#459`, `#461`–`#465`, `#469`–`#474`, `#490`–`#493`)**:
  * Served control (`:8000`) and worker (`:8001`) listeners on a single uvicorn event loop, unblocked dashboard event-loop queries with bounded idle polling, and added webhook run cancellation (`#461`–`#463`).
  * Added durable boundary audit logger, `GET /v1/audit`, searchable **Audit Trail** tab, node `cordon`/`uncordon`/`drain`/`quarantine` REST & CLI commands, and job priority-bump / force-requeue controls (`#470`–`#474`).
  * Added daily redacted journald log anomaly digest via Gemini Flash (`#464`/`#465`) and performance regression guards (`#469`).
  * Fixed Oracle ADB active-lease leak on `reclaim_expired_leases()` (`#492`), added stale worker TTL pruning in `hydrate_from_store()` (`HEXAQUEUE_STALE_WORKER_TTL_SECONDS`, closes `#490`), and updated zero-cost local workstation detail drawers to show resetting heartbeat expiry with `(♥)` instead of cloud scale-down TTL labels (closes `#491`).
* **Documentation & Quality (`#476`, `#478`)**:
  * Chapterized office demo pages, consolidated guides, added GitLab Runner / Kueue WIP stubs, and addressed automated test-gap/ADR/docstring audit findings.

## v0.18.0 (2026-12-26)

### `hexaqueue-client` SDK (Sync + Async), Full Workspace Realignment & HTTP Codec Negotiation

* **Typed Python Client SDK (`hexaqueue_client`, `#431`, `#432`, `#434`)**:
  * Introduced `hexaqueue-client` with `ClientConfig`, typed DTOs, `HexaqueueClientPort`, `InMemoryHexaqueueClient`, and `CodecRegistry` / CQRS (`execute_query`, `execute_command`) integration.
  * Extracted shared non-I/O protocol logic into `HttpClientCore` (`adapters/http_base.py`) so `HttpHexaqueueClient` (sync) and `AsyncHttpHexaqueueClient` (async) stay strictly aligned on headers, framing, error mapping, and DTO parsing.
  * Added `login()`, `auth_me()`, and `rotate_password()` to `HttpHexaqueueClient` (`#432`) and exposed the `hexaqueue[client]` umbrella extra.
* **Workspace-Wide Client Realignment (`#431`, `#432`, `#433`, `#436`)**:
  * Migrated `hexaqueue-executors` (`HttpExecutorTransport`), `hexaqueue-cli` (team commands, `auth_rotation.py`, `commands/auth.py`), `pytest-hexaqueue` (`cancel_run_sync()` + async dispatch methods; raw tarball upload stays streaming), and `hexaqueue-dashboard` (`_delegate_login_to_controller()`) onto `hexaqueue-client`.
  * Added pure-stdlib PEP 562 lazy re-export helper (`pytest_hexaqueue._lazy`) so loading the `pytest11` entry point defers `hexaqueue_core`/`hexastack_core` imports until needed (`#433`).
* **Server/Worker Codec Negotiation & CI Stability (`#430`, `#435`)**:
  * Added HTTP codec negotiation helpers for `hexaqueue-server` (`codec_negotiation.py`) and `hexaqueue-worker` (`codec_client.py`) (`#430`).
  * Fixed the `ci-finalize` timeout race in `.github/actions/finalize-async/action.yml` (`poll-timeout-seconds: 1200`) and `.github/workflows/ci.yml` so slow `E2E` runs no longer deadlock `ci-success` (`#435`).

## v0.17.0 (2026-12-25)

### `hexaqueue-executors`, Binary Payload Codecs, ClamAV + YARA-X Scanning & Office Demos

* **Drop-In Distributed Executors (`hexaqueue_executors`, `#125`–`#129`, `#427`, `#428`)**:
  * Introduced `hexaqueue-executors` (zero heavy core dependencies) with `HexaqueueExecutor` (PEP 3148 `concurrent.futures.Executor`), `HttpExecutorTransport` (stdlib `urllib.request`), and hermetic `InMemoryExecutorTransport`.
  * Added optional lazy-loaded adapters via `require_dependency(...)`: `HexaqueueJoblibBackend` / `register_backend()` (`[joblib]`), `HexaqueueStudyRunner` (`[optuna]`), `HexaqueueDuckDBExecutor` (`[duckdb]`), and `HexaqueuePolarsExecutor` (`[polars]`).
  * Added umbrella extras (`hexaqueue[executors]`, `joblib`, `optuna`, `duckdb`, `polars`, `all`), compatibility matrix & drop-in examples in `packages/hexaqueue_executors/README.md`, and mirrored `docs/ecosystem.md`.
* **Negotiated Binary Payload Codecs (`hexaqueue_core`, `#231`, `#426`)**:
  * Added `PayloadCodecPort`, `PayloadContentType` (`application/json`, `application/msgpack`, `application/vnd.apache.arrow.stream`), RFC 9110 `negotiate_content_type()` / `negotiate_content_encoding()` with JSON fallback, `JsonPayloadCodec`, `MsgpackPayloadCodec` (typed control-plane structs, zero network `pickle`), `ArrowIpcPayloadCodec`, threshold-gated compression framing (`gzip`, optional `zstd`/`lz4`), and `CodecRegistry`.
  * Removed nested `[tool.pytest.ini_options]` from `hexaqueue_core` and `hexaqueue_executors` and added `_normalize_nodeid_for_cwd()` in `pytest-hexaqueue` (`#427`) so single-package cloud slices always emit repo-relative node IDs.
* **Security Scanning, Pool-Scoped Fair-Share & Cluster Auth (`hexaqueue_scanner`, `hexaqueue_server`, `hexaqueue_dashboard`, `#407`–`#425`)**:
  * Paired ClamAV daemon with YARA-X in the default security port (`#417`, `#419`, `#422`) and added weekly YARA-Forge rules update script and timer (`#425`).
  * Enforced pool-scoped fair-share in job leasing with benchmarks (`#418`), adopted `@single_adapter_only` / `@consolidate` port contracts (`#424`), and bumped `hexastack` to `0.15.0` (`#423`) and `hexaqual` to `0.17.1` (`#406`, `#410`).
  * Mounted `/auth` routes directly on `hexaqueue-server` with Dashboard delegation (`#407`, `#411`), added workstation self-service & `#408`/`#409` fixes (`#412`), shipped **"A Day in the Office"** Ch 0–6 split-view demos (`#410`, `#414`), 2×2 cross-surface E2E parity matrix (`#413`), and expanded Hypothesis property tests (`#415`, `#416`).

## v0.16.1 (2026-12-22)

### Teams Dashboard Tab, Collateral Hydration Hygiene & Stabilization

* **Dashboard Teams Management Tab (`hexaqueue_dashboard`, `#403`)**:
  * Mounted `render_teams_section()` as a dedicated **Teams** tab on the Dashboard wired to `build_team_summary_rows()`.
  * Added role-filtered team cards, admin-only Create/Delete Team dialogs, and `team_lead`/admin Members add/remove modals with lead/member role selection.
* **RBAC Store Ownership & Stabilization (`hexaqueue_server`, `hexaqueue_dashboard`, `#399`, `#400`, `#402`)**:
  * Moved `domain/rbac.py`, `ports/rbac.py`, `adapters/rbac_schema.py`, `adapters/migrations/`, and `adapters/rbac_store/` from `hexaqueue-dashboard` into `hexaqueue-server` and wired `app.state.rbac_store = create_rbac_policy_store()` directly in `create_server_app()`, resolving live `/v1/teams` `503` responses with zero circular dependencies.
  * Suppressed duplicate and startup-reconciliation terminal run notifications in `lifecycle.py` / `hydration.py` (`#400`).
  * Fixed `.github/scripts/finalize_async.sh` sibling-job timeout handling (`POLL_TIMEOUT_SECONDS=900`, exclude `conclusion: null` from `failed_jobs`, post `state=pending` on timeout) (`#399`).
* **Collateral Hydration Hygiene (`hexaqueue_collateral`, `hexaqueue_core`, `hexaqueue_dashboard`, `#401`)**:
  * Forwarded optional `metadata` (`id`, `job_id`, `owner`, `kind`, `tier`) as OCI `opc_meta` in `OciPresignedStorageAdapter.put_object()` and requested `timeCreated`/`timeModified` in `list_objects()`.
  * Deleted `.meta.json` sidecars and remote CAS objects in `delete_bundle()` / `evict_expired()` to prevent ghost resurrection on restart.
  * Reused sidecar metadata and remote timestamps during `_hydrate_remote_objects()`, added `reconcile_remote_objects=False` opt-out, and displayed compact `sha256_short` (with full `id · sha256_short · size_display` tooltip) in the Dashboard collateral table.

## v0.16.0 (2026-12-22)

### First-Class Teams, Workstation Pull-Workers, Lease Persistence & Fair-Share Math

* **First-Class Teams, M:N Memberships, Derived `TEAM_LEAD` & Pool-Scoped Fair Share (`hexaqueue_core`, `hexaqueue_server`, `hexaqueue_dashboard`, `hexaqueue_cli`, `#383`, `#391`, `#393`, `#394`, `#396`)**:
  * Added `TeamSpec`, `TeamMembership`, `AuthzContext.lead_team_ids`, `has_team_access`/`is_team_lead`, derived `Role.TEAM_LEAD` bit, and Alembic migration `0004_teams` (`#391`).
  * Implemented 8 team/membership methods on `RbacPolicyPort` across Memory, SQLite, and Oracle ADB stores, wired into `get_authz_context` and Dashboard `Identity.claims["teams"]` (`#393`).
  * Added `/v1/teams` REST router, `hq team {list,show,create,delete,add-member,remove-member}` CLI commands, and `--team-id` on `hq node join` (`#394`).
  * Added pool-scoped fair-share accounting (`PERSONAL` = 0 cost, `TEAM` under `root -> team:<id> -> team:<id>:<owner>`, `SHARED` under `root`), Dashboard profile/teams view helpers, and full mathematical documentation in `docs/guides/scheduling-explainability.md` (`#396`).
* **Workstation Pull-Workers, Soft-Affinity Scheduling & Resource Guardrails (`hexaqueue_worker`, `hexaqueue_cli`, `hexaqueue_server`, `#348`, `#373`, `#375`, `#380`, `#381`, `#382`, `#386`, `#387`)**:
  * Added `hq node join`/`leave` with `PERSONAL`/`TEAM`/`SHARED` trust tiers, battery/AC/CPU/memory safeguards, `--ocpus` / `--max-cpus` subprocess thread caps, and `PERSONAL -> TEAM -> SHARED local -> cloud` soft-affinity scheduling.
  * Propagated `owner_id` on `POST /v1/test/runs` so GitHub OIDC-attributed jobs route cleanly to personal workstations.
* **Persistence & Data-Propagation Integrity (`hexaqueue_server`, `hexaqueue_core`, `#384`, `#385`, `#388`, `#389`, `#390`)**:
  * Added DB-backed `LeaseCoordinatorStorePort` (`hexaqueue_lease_workers`, `hexaqueue_active_leases`, `hexaqueue_pending_tasks`) hydrated on server lifespan startup (`#389`).
  * Preserved `owner`, `tags`, and `notifications` across run hydration (`#388`), set `RunSpec.owner` and forwarded full `collateral_ids` (`#390`), and fixed contradictory run notifications by passing effective job snapshots and outcomes (`#385`).
* **CI, Ops, Dashboard & Security Hardening (`#347`, `#354`, `#357`, `#362`, `#363`, `#364`, `#365`, `#366`, `#367`, `#368`, `#369`, `#370`, `#377`, `#389`, `#395`, `#397`)**:
  * Added `--fail-fast`, `hq rerun` / `role=rerun` / Dashboard rerun actions, `hq cluster restart` + timeline maintenance bar, Owner Filter, read-only infra logs, Tutorial 6, latest-attempt outcome dedup, and standardized run/collateral naming.
  * Migrated to `yara-x`, enabled scheduled Prowler posture audits, locked `uv sync` + `pip-audit`, mitigated Dependabot `#82` (`orjson` via `meteorjson[orjson]`), resolved CodeQL alerts (`#365`, `#397`), and bumped GitHub Actions (`#395`).

## v0.15.0 (2026-12-14)

### Multi-User RBAC, Zero-Trust Auth, CLI Presenter Registry & Branded PWA Offline Screen

* **Bitmask RBAC, OPA/OpenFGA, Scoped Bot Tokens & Session Management (`hexaqueue_core`, `hexaqueue_server`, `hexaqueue_dashboard`, `hexaqueue_cli`, `#181`, `#336`, `#341`, `#342`)**:
  * Implemented 8 human roles (`guest`, `viewer`, `user`, `team_lead`, `finops`, `auditor`, `operator`, `admin`) via `Role(IntFlag)`, 54 dot-notation permissions, `hexastack-db` Alembic migrations (`0001`–`0003`), OPA/OpenFGA + OpenFeature integration, `csp.inspect_native` DTO redaction, scoped bot tokens (`hxq_<prefix>.<secret>`), and `RBAC.md`.
  * Added CLI/workstation session tracking (`0003_cli_sessions`) with OS/IP/user, admin-all view, and Suspend/Resume/Revoke in the Profile modal and API (`#335`, `#341`).
  * Replaced binary `User` / `Admin` `<fieldset>` boxes on the Dashboard with a permission-gated flat tab bar driven by `AuthzContext`, migrated `/v1/cluster/settings*` and `/v1/budget/strategy` to `require_permission(...)`, and added 8-role parameterized RBAC tests (`#342`).
* **Provider-Agnostic External Identity Linking & Fail-Closed GitHub OIDC Attribution (`hexaqueue_core`, `hexaqueue_server`, `hexaqueue_dashboard`, `pytest_hexaqueue`, `#324`, `#332`)**:
  * Added `hxq_principal_external_identities` across Memory/SQLite/Oracle ADB, `ExternalIdentityProviderPort`, RFC 8628 `GitHubDeviceFlowClient`, `/auth/me/{provider}/device-{start,poll}`, and Profile modal linking (`#324`).
  * Wired fail-closed GitHub OIDC JWT verification (`ExternalIdentityResolverPort`, `GitHubOidcVerifier`, `X-Hexaqueue-GitHub-OIDC`, `id-token: write`) for CI submission attribution and `"mine"` notification scoping (`#332`).
* **CLI Multi-Cluster Contexts & `@presenter` / `PresenterRegistry` (`hexaqueue_cli`, `hexaqueue_server`, `#252`, `#208`, `#333`, `#334`, `#342`)**:
  * Added `~/.config/hexaqueue/contexts.toml` (`0600`), `hq context`, `hq auth {login,whoami,logout}`, federated `hq node list --all-clusters`, `hq --role` (`ContextVar`), and `X-Hexaqueue-Token` forwarding (`#252`, `#333`, `#334`, `#342`).
  * Adopted `hexastack_cqrs` `@presenter` and `PresenterRegistry` across `Generic` response DTOs and all CLI presentation call sites (`#208`, `#342`).
* **OCI IAM Hardening, Tailscale Hardening & Branded PWA Offline Screen (`deploy/tofu/oci`, `deploy/tailscale`, `hexaqueue_dashboard`, `#311`, `#313`, `#326`, `#328`, `#343`)**:
  * Narrowed `hq-controller-dg` / `hq-worker-dg`, added opt-in free-tier OCI Logging/Monitoring + `$30/mo` budget guardrail and filtered worker `journald` shipper (`#311`, `#326`).
  * Added Tailscale UDP `41641` NSG rule, least-privilege `deploy/tailscale/policy.hujson`, and hardening runbook (`#328`).
  * Adopted `hexastack-ui>=0.14.1`, mitigated `orjson` CVEs (`PYSEC-2026-4403..4406`) via `meteorjson[orjson]` + `exclude-dependencies = ["orjson"]`, and mounted the branded `/dashboard/offline.html` PWA fallback screen (`#313`, `#343`).
* **Tutorials & CI Stability (`docs/tutorials`, `.github/workflows`, `#321`, `#325`, `#329`, `#330`, `#337`, `#338`, `#344`)**:
  * Added Tutorial 4 (Distributed Pytest & Mutation Testing on GitHub Actions) and Tutorial 5 (Zero-Trust Operator Console) (`#344`).
  * Fixed CI duration breakdown (`#321`, `#329`), CAS `/v1` lookup path + `tarinfo.mode` (`#337`, `#338`), mutation slice splitting (`slices: "8"`), and deterministic E2E UI settle helpers (`#325`, `#330`).

## v0.14.0 (2026-12-12)

### Flow Metrics, Responsive PWA Dashboard, Gantt Timeline, Multi-Pool Observability & Unified `node24` Action

* **Job & Worker Lifecycle Flow Metrics (`hexaqueue_core`, `hexaqueue_server`, `hexaqueue_cli`, `hexaqueue_dashboard`, `#213`, `#318`)**:
  * Added pure domain flow-metrics models and quantile/interval-merging calculations (`domain/flow_metrics.py`) reusing existing `JobSpec.created_at`, `running_at`, `completed_at`, and `lifecycle_events`.
  * Exposed RBAC-scoped `GET /v1/metrics/flow?window=1h|24h|7d|30d` (`adapters/api/metrics.py`), `hq cluster metrics`, and a **Flow Metrics** tab inside History Explorer with accessible inline stacked-bar SVG charts, latency percentile cards, terminal outcome breakdown, and admin-only worker lifetime/idle tables.
* **Responsive Mobile Dashboard & Opt-In PWA (`hexaqueue_dashboard`, `#284`, `#302`, `#303`, `#304`, `#307`, `#308`, `#309`, `#198`)**:
  * Adopted `hexastack_ui` `0.14.0` responsive primitives (`create_responsive_table`, `render_kv_strip`, `configure_responsive_drawer`) and opt-in PWA helper (`manifest.webmanifest` + pass-through `sw.js` with `HEXAQUEUE_PWA_*` overrides and brand logo variants `#305`).
  * Restored desktop secondary columns (`max-md:hidden`), maximized mobile slide-overs, stabilized `mobile-portrait` grid sync, and added seeded SQLite full-gamut 2-process production E2E + live URL override + demo video recording (`#309`).
* **History Explorer Timeline / Gantt & Drawer Stats (`hexaqueue_dashboard`, `#255`, `#285`, `#288`, `#293`, `#296`, `#297`)**:
  * Added History Explorer **Timeline** Gantt tab (`static/history_timeline.js`, latest-10-runs cap with `Load More Runs (+10)`, vertical `dataZoom`, clickable Job & Run slide-overs) and pending/run time stats + job status counts in Run and Group drawers (`#255`).
* **Multi-Pool Scaling, Collateral GC & Notification Hardening (`hexaqueue_core`, `hexaqueue_server`, `hexaqueue_dashboard`, `hexaqueue_cli`, `#215`, `#268`, `#277`, `#280`, `#281`, `#286`, `#287`, `#289`, `#292`, `#294`, `#295`, `#300`)**:
  * Added priority-ordered multi-pool burst table (`pool_states`) and provisioning strobe fix (`#289`, `#292`), plus Fair-Share active-job scoping (`#283`).
  * Added unused temporary collateral purge (`Purge Selected` multi-select), TTL column, sorted newline Active Usage display, deterministic gzip CAS hashing/in-flight dedup/approval lease gate, and persisted `CollateralGcConfig` via `ClusterSettingsPort`.
  * Added cluster intake pause (`#251`), prefix grouping & unified CI runs (`#253`), Apprise ops alerts (`#260`, `#270`, `#274`), per-user `run_triggers`/`job_triggers` & ownership scopes, and per-target notification circuit breaker (`5m -> 15m -> 45m -> 60m` cap + `HALF_OPEN` probe, `#280`).
* **CLI Operational Observability & Unified `node24` Action (`hexaqueue_cli`, `action.yml`, `#212`, `#290`, `#291`, `#310`)**:
  * Closed `hq cluster` operational observability gaps and Mode 1/Mode 2 RBAC/SSH boundaries (`#310`).
  * Upgraded Marketplace `action.yml` to `node24` with unified `role: setup | probe | finalize | cancel`, extracted `.github/actions/cluster-probe`, and moved scheduled fuzzing & mutation workflows to async Hexaqueue dispatch (`#290`, `#291`).
* **Security & Quality Hardening (`#317`, `#12`)**:
  * Fixed `py/path-injection` workspace traversal guards (`_RUNS_ROOT` + `realpath` + `startswith` sanitizer in `test_runs.py`), `py/incomplete-url-substring-sanitization`, `py/undefined-export` in `pytest_hexaqueue`, and code-quality CodeQL alerts (`#317`); dismissed 22 verified false positives and closed umbrella issue `#12`.

## v0.13.0 (2026-12-03)

### Async CI Callbacks, Marketplace Action, Cluster Settings & Hierarchical DAG Grouping

* **Async CI Check Runs & GitHub Marketplace Action (`hexaqueue_server`, `action.yml`, `.github/actions/finalize-async`, `#256`, `#263`, `#264`, `#266`)**:
  * Added `mode: sync | async` and `resolve_mode` in `action.yml` / `action_main.py`, durable `GitHubCallbackDispatcher` + outbox, and `.github/actions/finalize-async` (`COMPLETED`/`SUCCEEDED` + deferred PR `ci-duration` updates) for non-blocking `repository_dispatch` (`hexaqueue-run-completed`) CI finalization.
  * Added RBAC-safe PR label overrides (`ci:skip-mutation`, `ci:local-only`, `ci:async`) and `local-only` action input (`#258`).
* **Hierarchical `group_path` & Cascade Cancel (`hexaqueue_core`, `hexaqueue_server`, `hexaqueue_dashboard`, `#221`, `#246`)**:
  * Added hierarchical `group_path` rendering, `CancelGroupCommand` subtree/cascade cancellation, and single top-level runs per package in CI.
* **Cluster Settings, Job Deadlines & Observability (`hexaqueue_core`, `hexaqueue_server`, `hexaqueue_dashboard`, `#214`, `#218`, `#250`, `#254`, `#259`, `#261`, `#262`)**:
  * Added foundational `ClusterSettingsPort` (ADB/SQLite + `0600` JSON file, `persisted_wins` vs. `env_wins` precedence, secret refs/encryption).
  * Added per-job `timeout_seconds` / `deadline_at` surfacing, worker idle scale-down TTL, burst-pool scaling observability, and polling flicker fix on Active Nodes / Fair-Share tabs.
* **Concurrency & CI Hardening (`hexaqueue_core`, `hexaqueue_server`, `deploy/tofu/oci`, `#241`, `#248`, `#249`, `#265`)**:
  * Fixed `CrossLoopAsyncCondition.wait()` lock re-acquisition under cancellation and `_wait_for_completion_or_disconnect` clean task exit when `Request.is_disconnected()` swallows `CancelledError`.
  * Enabled `hexaqual-iac` strict IaC gate, path-scoped CI jobs, and ephemeral public IPs + strict NSG replacing the OCI NAT Gateway.

## v0.12.2 (2026-11-27)

### Lazy Plugin Imports, Slice Worker Coverage Isolation & Deployment Hardening

* **Pytest Plugin & Coverage Isolation (`pytest-hexaqueue`, `hexaqueue-worker`, `hexaqueue-server`, `#237`, `#238`)**:
  * Deferred `hexaqueue_core` imports in `pytest_hexaqueue.infra.plugin` so loading the `pytest11` entry point does not eagerly import `hexastack_core` before `pytest-cov` initializes coverage tracing.
  * Passed `-p no:hexaqueue` in `LocalSliceRunner.execute_slice`, `WorkerAgent._run_pytest_slice`, and `_build_slice_cmd` so local and cloud slice subprocesses isolate coverage instrumentation.
* **Worker & Deployment Fixes (`hexaqueue-worker`, `deploy/`, `#229`, `#230`, `#235`, `#236`)**:
  * Improved user-installed `uv` binary discovery and daemon virtualenv environment isolation (`#229`).
  * Added Tailscale Serve systemd unit and proxy-header configuration for operator dashboard access (`#236`).
  * Adopted `hexaqual v0.13.0` guardrails (`#235`) and synchronized documentation accuracy fixes across package READMEs (`#230`).

## v0.12.1 (2026-11-24)

### Worker Workspace Dependency Sync, Umbrella Lockstep Bounds & Pages Workflow Hardening

* **Remote Workspace Sync (`hexaqueue-worker`, `#228`)**:
  * Updated `WorkerAgent` (`_uv_project_cmd_prefix` used by `_run_pytest_slice()` and `_resolve_command_invocation()`) to pass `--all-packages --all-extras --all-groups` to `uv run --project <workspace>` so multi-package workspaces (e.g. `hexastack`) resolve member and optional dependencies on remote cloud slices without impacting single-package repositories.
* **Lockstep Subpackage Pinning (`hexaqueue`)**:
  * Pinned lockstep `>=0.12.1` minimum version bounds across all 13 internal dependencies in `packages/hexaqueue/pyproject.toml` so downstream consumers never resolve stale `hexaqueue-*` or `pytest-hexaqueue` wheels alongside newer umbrella releases.
* **Documentation & Release Workflows**:
  * Added `Tested on Hexaqueue` badges across root `README.md` and all 14 subpackage `README.md` files (`#228`).
  * Split `.github/workflows/docs.yml` into separate `build` and `deploy` jobs to eliminate GitHub Pages artifact propagation/rerun collisions.

## v0.12.0 (2026-11-24)

### Multi-Pool OCI Autoscaling, Oracle ADB Persistence, CLI CQRS Alignment & Operator Dashboard

* **CLI CQRS Alignment & Remote Controller Support (`hexaqueue-cli`, `hexaqueue-core`, `#145`, `#207`)**:
  * Unified CLI commands and `ClientPort` with the CQRS pipeline and remote HTTP controller (`HEXAQUEUE_CONTROLLER_URL`), aligning controller and collateral HTTP adapters.
  * Added operator password rotation and dashboard SSH tunnel commands (`hq cluster tunnel` / password rotation).
  * Hardened local subprocess `CancelledError` cleanup and detached run session teardown to prevent orphaned subprocess deadlocks.
* **Multi-Pool OCI Autoscaling, Capacity Fallback & Restart Reconciliation (`hexaqueue-server`, `hexaqueue-worker`, `#139`, `#141`, `#206`, `#225`, `#226`)**:
  * Implemented priority multi-pool OCI capacity fallback (`HEXAQUEUE_OCI_INSTANCE_POOL_IDS`, e.g., `A1 -> A4 -> E5`) with capacity preflight checks, TTL verdict caching, circuit-breaker skipping, and periodic pool reconciler.
  * Added single-flight coalesced autoscaler reconciliation, terminal-state instance filtering (`Terminated`/`Stopping`/`Stopped` exclusion), and per-pool error isolation.
  * Added capacity-aware `/health/ready`, graceful `SliceLeaseCoordinator.shutdown()` flush, startup orphan job/run reconciliation across persisted storage, HA Database/Kubernetes lease leader election adapters, and subordinate GCP `e2-micro` spillover adapter.
* **Oracle Autonomous Database Persistence (`hexaqueue-server`, `#137`, `#144`, `#154`, `#206`)**:
  * Added Oracle ADB `SchedulerStoragePort` adapter with write-behind outbox, mTLS `MERGE` binds, controller startup hydration, and persistent collateral metadata storage.
* **Reactive NiceGUI Operator Dashboard & WCAG 2.1 AA Compliance (`hexaqueue-dashboard`, `#142`–`#200`, `#188`, `#204`)**:
  * Built standalone FastAPI + NiceGUI operator dashboard with `hexastack-auth` RBAC, role switcher, HTTPS guard, and Playwright `axe-core` WCAG 2.1 AA E2E verification gate.
  * Added SSE live updates, sortable Jobs, Runs & DAG, and Collateral & Quarantine tables, unified inspection drawers, live log tailing, owner identity propagation, fair-share quotas, live node topology & burst telemetry (removing fabricated fallback nodes), and History Explorer analytics charts.
* **Distributed CI Hardening, Worker Isolation & `hexaqual v0.12.1` Adoption (`hexaqueue-worker`, `pytest-hexaqueue`, `.github/workflows/`, `#195`, `#197`, `#209`, `#216`, `#223`)**:
  * Hardened worker task environment isolation, command/inline coverage aggregation, cancelled lease eviction, and slice timeout alignment.
  * Adopted `hexaqual v0.12.1` with AST-weighted LPT mutation planning, `PRIVATE`-mode pytest-gremlins execution, and operator sharding.

## v0.11.0 (2026-11-10)

### Cluster Operations CLI, Cloud Mutation Offloading & Comprehensive Docs Overhaul
* **Comprehensive Documentation Overhaul (`docs/`, Issue #120)**:
  * Authored comprehensive guide `docs/guides/environment-and-configuration.md` covering plane secrets isolation, configuration precedence, and environment variables.
  * Authored step-by-step production runbook `docs/guides/oci-deployment-guide.md` covering OCI Ampere A1 Free-Tier setup, VCN topology, Object Storage CAS, and hardened systemd service units.
  * Authored workload submission guide `docs/guides/workload-submission.md` covering test slicing via `pytest-hexaqueue`, mutation testing offloading via `hexaqual mutate --cluster`, and custom `JobSpec` DAG submission.
  * Authored Tutorial 0 `docs/tutorials/00-quickstart-local-cluster.md` demonstrating turnkey 5-minute local cluster setup with zero cloud spend.
  * Rigorously enforced zero disclosure of real cloud identifiers, authorization tokens, and private keys.
* **Cluster Mutation Verification Offloading (`.github/workflows/ci.yml`, `.github/workflows/cluster-mutation.yml`)**:
  * Offloaded CI and scheduled mutation testing directly to Hexaqueue cloud worker clusters, reducing test execution times from 60+ minutes to 25 seconds.
  * Integrated direct-only mutation scoping with `hexaqual[all]>=0.10.5`.
* **Cluster Operations & Diagnostics CLI (`hexaqueue-cli`)**:
  * Added first-class OCI instance pool adapter with full test parity.
  * Implemented `hq cluster journal` to stream systemd logs over SSH tunnels.
  * Implemented `hq cluster pool` with self-delegating remote SSH invocation for pool status inspection.
  * Enhanced `hq node ssh` with direct jump-host access (`--direct`) for private worker subnets.
  * Streamlined operations by removing obsolete standalone ops scripts.

## v0.10.0 (2026-11-10)

### Unified WorkerAgent & SliceLeaseCoordinator for Arbitrary JobSpec DAG Execution
* **Arbitrary DAG Execution Framework (`hexaqueue-worker`, `hexaqueue-server`)**:
  * Unified `WorkerAgent` and `SliceLeaseCoordinator` to support arbitrary `JobSpec` DAG execution alongside test slicing.
  * Enabled generic job payload ingestion, distributed execution, and collateral management across worker pools.
* **Dev Dependencies Upgrade**:
  * Upgraded workspace dependencies to official PyPI releases and synchronized release tooling.

## v0.9.1 (2026-11-09)

### Remote Worker Project Hydration & Unified Cloud Execution
* **Remote Worker Project Hydration (`hexaqueue-worker`)**:
  * Updated `WorkerAgent._run_pytest_slice` to pass `--project <workspace>` to `uv run`, guaranteeing correct virtual environment and root workspace discovery across dynamically unpacked cloud test slices.
  * Added unit test coverage for project workspace flag resolution.
* **Workflow Consolidation & CI Unification (`.github/workflows/ci.yml`)**:
  * Retired standalone `.github/workflows/pytest-distributed.yml` canary, unifying all distributed test execution, zero-trust SSH tunneling, and OCI Ampere A1 pool bursting directly under `.github/workflows/ci.yml`.
  * Gated all pull requests and main pushes strictly through the consolidated `CI Success (All Required Checks)` branch protection gate.
* **Property-Based Invariant Fuzzing (`pytest-hexaqueue`)**:
  * Authored property-based invariant test suite in `packages/pytest_hexaqueue/tests/properties/test_slicer_fuzz.py`, verifying partition completeness and disjointness algebraic properties across `RoundRobinTestSlicer` and `FileContiguousTestSlicer`.
  * Optimized test item generator strategies for high-throughput headless CI runner execution.

## v0.9.0 (2026-11-07)

### Elastic Scale-to-Zero Cloud Worker Pool & Pure DI Composition Root (ADR-008)
* **Elastic Scale-to-Zero Worker Instance Pool (`ADR-008`, `hexaqueue-server`)**:
  * Implemented `BudgetAwareInstancePoolAutoscaler` coordinating with `SliceLeaseCoordinator` to dynamically scale OCI Ampere A1 compute pools on queue demand and down to 0 instances when idle.
  * Added `OciInstancePoolAdapter` with dynamic compartment resolution from instance pool lifecycle inspection and zero-trust private subnet confinement (`10.0.2.0/24`).
* **Pull-Based Worker Agent Daemon (`hexaqueue-worker`)**:
  * Implemented autonomous `WorkerAgent` executing on private worker nodes, polling `/worker/{id}/lease`, pulling collateral packages, executing test slices in isolated virtualenvs, and reporting outcomes via `/worker/{id}/report`.
  * Configured turnkey systemd service and cloud-init bootstrap automation (`worker_bootstrap.sh`) with registration retry backoff and automated self-healing.
* **Authentic OCI Object Storage PAR Transport (`hexaqueue-core`, `hexaqueue-collateral`)**:
  * Added `OciPresignedStorageAdapter` providing authentic Pre-Authenticated Request (PAR) upload and download URLs directly from OCI Object Storage bucket `hexaqueue-collateral`.
  * Hardened `LocalCollateralServiceAdapter` quarantine promotion to await asynchronous OCI upload coroutines and provide signed remote download links to workers.
* **Pure Hexagonal Container Dependency Injection (`hexaqueue-server`)**:
  * Centralized runtime composition root in `bootstrap_server_container` (`infra/bootstrap.py`), wiring storage, autoscalers, pipelines, and lease coordinators into `ContainerPort`.
  * Completely eliminated global singletons and mutable module state (`_DEFAULT_COORDINATOR`, `set_lease_coordinator`).
  * Replaced lazy imports in route handlers with FastAPI `Depends(get_lease_coordinator)` resolving cleanly from the application container.
* **Import Hygiene & Zero Lazy Imports (`pytest-hexaqueue`, test suites)**:
  * Relocated all standard library and internal in-function imports to module top-levels, passing AST lazy import audits with zero violations.
* **Declarative Cloud IaC Automation (`deploy/tofu/oci`)**:
  * Authored complete OpenTofu stack for OCI VCN, private worker subnets, NAT/Service gateways, network security groups, instance configurations, and instance pools.

## v0.8.5 (2026-11-05)

### Scoped Coverage Normalization & Managed SSH Tunneling
* **Scoped Coverage Source Path Normalization (`pytest-hexaqueue`)**:
  * Normalized remote unpacked test slice coverage paths against host workspace root, ensuring seamless coverage aggregation across hybrid distributed executions.
* **Managed SSH Tunnel Lifecycle (`pytest-hexaqueue`)**:
  * Implemented `_managed_ssh_tunnel` context manager auto-managing background SSH port forwarding tunnels during remote cluster test execution.

## v0.8.4 (2026-11-05)

### Subprocess Environment Isolation & Test Parity
* **Subprocess Environment Sanitization (`hexaqueue-server`)**:
  * Stripped `HEXAQUEUE_*` environment variables from slice test runner child subprocesses to prevent recursive remote cluster dispatch loops.
  * Isolated cluster CLI test suites and unified action package synchronization.

## v0.8.3 (2026-11-04)

### Remote Worker SQLite Coverage Path Translation
* **SQLite Coverage Database Remapping (`pytest-hexaqueue`)**:
  * Added path translation logic for SQLite `.coverage` files harvested from isolated remote worker execution environments back to root repository workspaces.

## v0.8.2 (2026-11-04)

### CAS Collateral API Prefix Alignment & Isolated Remote Virtualenv Sync
* **CAS Collateral Endpoint Prefix Alignment (`pytest-hexaqueue`)**:
  * Updated `HexaqueueTestDispatchClient.find_collateral_by_checksum` and `upload_collateral_bundle` to target `/api/v1/collateral/checksum/{sha256}` and `/api/v1/collateral/stage`, matching the mounted `/api/v1` router prefix on `hexaqueue-server`.
* **Single-Pass Remote Workspace Environment Sync (`hexaqueue-server`)**:
  * Added `_sync_workspace_environment` to synchronize extracted `uv.lock` workspaces once prior to parallel slice execution (`_UV_SYNC_LOCK`) and execute slices directly via `workspace_dir/.venv/bin/python -m pytest` with isolated `VIRTUAL_ENV` and `PATH`.

## v0.8.1 (2026-11-04)

### Standalone CLI Packaging & Composite Action Hardening
* **Standalone CLI Dependency & Entrypoint Completeness (`hexaqueue`, `hexaqueue-core`, `hexaqueue-server`)**:
  * Added `[project.scripts]` (`hq` and `hexaqueue`) directly to the umbrella `hexaqueue` package so `uv tool install hexaqueue` and standalone runner installations expose the `hq` CLI entrypoint natively.
  * Added `hypothesis>=6.100.0` to `hexaqueue-core` runtime dependencies and `greenlet>=3.0.0` to `hexaqueue-server` runtime dependencies so standalone `hq cluster discover` and `hq cluster tunnel` invocations execute cleanly in minimal non-dev runner environments.
* **Composite GitHub Action Hardening (`action.yml`)**:
  * Added automatic `.env` variable export to `$GITHUB_ENV` (excluding raw base64 private keys) so `HEXAQUEUE_CLUSTER_HOST` and `HEXAQUEUE_SSH_USER` propagate to subsequent workflow steps.
  * Exported both `kebab-case` (`cluster-ready`, `cluster-host`) and `snake_case` (`cluster_ready`, `cluster_host`) composite action outputs for downstream job compatibility.
  * Ensured `$HOME/.local/bin` and `$PWD/.venv/bin` are appended to `$GITHUB_PATH` and active step `PATH`.

## v0.8.0 (2026-11-04)

### Composite GitHub Action & CAS Collateral Workspace Transport
* **Zero-Checkout CAS Collateral Workspace Packaging (`pytest-hexaqueue`, `hexaqueue-server`)**:
  * Decoupled test runner client environments from remote controller git worktrees: client workspaces package code-under-test into content-addressable `.tar.gz` archives and upload directly to `/collateral/stage`.
  * Implemented pluggable workspace archivers (`GitWorkspaceArchiver` via `git ls-files` with safety exclusions and metadata normalization, and `GenericWorkspaceArchiver` supporting `.gitignore` and `.ignore` path specs).
  * Added SHA-256 header validation, deduplication hit caching, and safe extraction with `filter="data"` on `hexaqueue-server`.
* **Turnkey Composite GitHub Action (`action.yml`)**:
  * Authored turnkey composite action `TheTrueSCU/hexaqueue` supporting environment secret hydration (`cluster-env`), zero-trust SSH tunneling (`auto-tunnel`), probe stages (`probe-only`), and interactive summary reporting (`step-summary`).
  * Converted `hexaqueue`'s own CI workflows to dogfood `uses: ./` across reachability probing and distributed test runs.
* **Security & Governance Invariants**:
  * Defaulted `LocalCollateralServiceAdapter` quarantine adapter to `NoOpSecurityQuarantineAdapter` for zero-trust private runner CI.
  * Preserved full test symmetry and 1:1 test parity across all newly authored port and adapter modules.

## v0.7.0 (2026-11-03)

### Zero-Trust Ephemeral Test Cloud Slicing & Security Hardening
* **Zero-Trust OpenSSH Confinement & Identity Isolation (`ADR-007`, `hexaqueue-core`, `hexaqueue-cli`)**:
  * Provisioned dedicated, unprivileged system account (`hexaqueue-ci`) with `/bin/false` login shell, no sudo privileges, and locked `authorized_keys` forced directives (`command="/bin/false",permitopen="localhost:8000"`).
  * Completely eliminated vendor-specific `OCI_HOST` and `OCI_USER` across runner configurations, default profiles, and CLI tools, standardizing on provider-agnostic `HEXAQUEUE_CLUSTER_HOST` and `HEXAQUEUE_SSH_USER`.
  * Removed all fallback defaults to administrative or generic accounts (`ubuntu`), enforcing least-privilege zero-trust access across CI and distributed runner profiles.
* **Ephemeral Git Worktree Isolation & Guaranteed Teardown (`pytest-hexaqueue`)**:
  * Isolated all distributed test slice executions inside dedicated, detached git worktrees under `/tmp/hexaqueue/runs/<session_id>/slice-<N>` branching from an immutable read-only cache.
  * Guaranteed 100% worktree purge and garbage collection upon session completion with zero state mutation on remote host nodes.
* **Hybrid Slicing Partitioning Engine (`pytest-hexaqueue`)**:
  * Added `--hq-local-slices` and `--hq-remote-slices` flags (and corresponding `local_slices` and `remote_slices` configuration profile options) enabling concurrent local and cloud test execution.
  * Supported dynamic automatic scaling via `auto` keyword: dedicating $\max(1, \text{cpu\_count} - 2)$ cores locally while over-partitioning $\max(4, \min(32, \text{tests} // 30))$ slices remotely for queue saturation.
  * Added `--hq-hybrid` flag for turnkey dual-plane local + cloud concurrent execution.
* **GitHub Actions CI Observability & Automated Fleet Reporting (`.github/workflows/ci.yml`)**:
  * Added dynamic Hexaqueue Fleet Discovery summary table to `$GITHUB_STEP_SUMMARY` during cluster probing.
  * Added automated `junit.xml` test execution analytics dashboard reporting engine type, test counts, outcomes, and aggregated duration to `$GITHUB_STEP_SUMMARY`.
  * Added topology diagram verification gate to enforce synchronization of architecture assets.
* **Architecture Topologies & Visual Governance (`scripts/docs/generate_topologies.py`)**:
  * Added `generate_ephemeral_cloud_slicing_diagram()` and rendered `docs/assets/topologies/ephemeral_cloud_slicing.png`.
  * Documented Section 4 in `docs/architecture.md` and updated `docs/guides/pytest-distributed-execution.md` with complete hybrid slicing matrix.

## v0.6.0 (2026-11-01)

### Features & Infrastructure Dogfooding
* **Native CI Dogfooding & Single-Pass Test Execution (`.github/workflows/ci.yml`)**:
  * Consolidated CI pipeline to natively schedule the entire unit and integration test suite (1,075 tests) via Hexaqueue (`--profile ci`), eliminating duplicate pipeline stages.
  * Verified 33% faster wall-clock execution (21.01s vs. 31.44s) compared to default `pytest-xdist -n 2` on standard 2-vCPU GitHub Actions runners due to reduced IPC scheduler lock contention.
* **Monorepo PEP 420 Namespace Package Traversal (`pyproject.toml`, `hexaqueue-server`)**:
  * Added `consider_namespace_packages = true` in `[tool.pytest.ini_options]` to prevent cross-package module shadowing across identical domain test filenames (`test_models.py`).
  * Hardened `_build_slice_cmd` across local subprocess and container workers to explicitly pass `"--import-mode=importlib"` and `"-o", "consider_namespace_packages=true"`.
* **Runner Profile Parity & Auto-Activation (`pytest-hexaqueue`)**:
  * Added `--profile` as a first-class alias for `--hq-profile` matching `hexaqual test run --profile <name>` conventions.
  * Supported implicit Hexaqueue activation whenever a named profile is supplied (`--profile` or `--hq-profile`).
* **Security & Vulnerability Remediation**:
  * Upgraded `opentelemetry-api` to `1.45.2` in `examples/monte-carlo`, remediating CVE-2026-114603 / Dependabot Alert #35.
  * Resolved CodeQL note Alert #79 in `pytest-hexaqueue` test infrastructure.
* **Ecosystem Upgrade**:
  * Upgraded workspace dev dependencies to official `hexaqual[all]>=0.10.0` from PyPI.

## v0.5.0 (2026-10-08)

### Security Audit Remediation & Hardening
* **Positive Administrative Elevation & Principle of Least Privilege (`hexaqueue-server`, `hexaqueue-dashboard`, `hexaqueue-cli`)**:
  * Enforced server-side validation of `HEXAQUEUE_ADMIN_TOKEN` when administrative elevation is asserted via `X-Hexaqueue-Elevate: true` or query parameters.
  * Bound `user_id` and elevation states strictly from authenticated context (`auth`), preventing request-body forgery and privilege escalation.
  * Removed unauthenticated `user_id != "default"` short-circuit bypasses across `handle_cancel_run`, `handle_get_run_status`, `handle_get_job`, `handle_list_jobs`, and `handle_get_logs`.
  * Added mandatory `--admin` flag requirement for privileged CLI commands (`hq exec`, `hq attach`).
* **OpenSSF Scorecard & Gold Policy Compliance**:
  * Remediated OpenSSF Scorecard high alert on `.github/workflows/docs.yml` (`DangerousWorkflowID` / untrusted `workflow_run` artifact download) by triggering directly on `push` to `main` with paths filter.
  * Added root `SECURITY.md` defining supported version matrix, coordinated disclosure SLA (90-day window, 48-hour critical acknowledgement), threat model, trust boundaries, and SLSA provenance guarantees.
  * Consolidated `.github/dependabot.yml` to native `uv` package ecosystem management.
* **Collateral Staging & Quarantine Hardening (`hexaqueue-collateral`, `hexaqueue-scanner`)**:
  * Enforced strict path traversal rejection (blocking `..`, `/`, `\`, and absolute paths) in `IngestionRequest.validate_invariants` and staging directory path resolution in `LocalCollateralServiceAdapter`.
  * Hardened `CompositeQuarantineScannerAdapter` and `LocalCollateralServiceAdapter` to fail closed with `CollateralState.QUARANTINED` when no scanning engines are operational or configured.
  * Surfaced rule compilation syntax errors in `YaraRuleScannerAdapter` rather than silently degrading to fallback heuristics.
* **Worker & Distributed Engine Integrity (`hexaqueue-worker`, `hexaqueue-workflow`)**:
  * Isolated scratch directory cleanup in a `finally` block in `LocalSubprocessRuntimeAdapter` to guarantee cleanup and prevent GPU capacity leakage on process failure.
  * Fixed intra-stage step barriers in `HexaqueueDistributedEngine` to resolve and await actual task futures rather than unawaited stage coroutines.
  * Wired `LocalStorageAdapter` for durable artifact staging across CLI workflow invocations.
* **Scheduler Algorithmic Corrections (`hexaqueue-core`, `examples/monopoly`)**:
  * Fixed conservative anchor slot allocation and dynamic backfill window adjustments to correctly reflect available capacity and start time horizons.
  * Bound slot allocation in monopoly simulation to configured tenant `job_count` and honored `checkpointable` configuration.
* **Static Analysis & CodeQL Resolutions**:
  * Resolved 15 active CodeQL alerts across `dag.py`, `explainability.py`, `notification.py`, `cgroups.py`, `broadcast.py`, `local.py`, `pty.py`, `telemetry.py`, and `main.py`.
* **Ecosystem Alignment & Secondary Port Contract Streamlining**:
  * Upgraded workspace dependencies across all subpackages to `hexastack-*>=0.8.0`, `hexaflow>=0.4.1`, and `hexaqual[all]>=0.9.1`.
  * Streamlined `NotificationDispatcher` in `hexaqueue-core` to directly invoke the modern `NotificationPort.notify(..., targets=...)` signature from `hexastack-core 0.8.0` without legacy fallback overhead.

## v0.4.0 (2026-09-20)

### Highlights & Features
* **Comprehensive CLI Expansion & Administrative Elevation (`hexaqueue-cli`)**:
  * Positive administrative elevation (`--admin`) required for privileged and destructive operations (`hq cancel`, `hq purge`, `hq workers drain`, `hq worker kill`).
  * Added `hq why` explainability command inspecting root-cause waiting reasons and placement barriers.
  * Added `hq top` real-time cluster telemetry console and interactive operator dashboard.
  * Added `hq schedule` cron/interval management, `hq workers` pool inspection, and `hq node` status commands.
  * Standardized surface parity and Rich formatting across all CLI subcommands.
* **Cron, Interval & One-Shot Scheduling Engine (`hexaqueue-server`, `hexaqueue-core`)**:
  * Persistent cron, interval, and deferred one-shot workload dispatchers.
  * Misfire grace period handling, overlapping execution guards, and dynamic schedule lifecycle management.
* **Dynamic Worker Pools, Autoscale & Draining (`hexaqueue-worker`, `hexaqueue-server`)**:
  * Coordinated worker heartbeats, dynamic worker pool autoscaling, and graceful node draining.
  * Workload eviction and reassignment on spot preemption or worker health failure.
* **Real-Time SSE Log Streaming & Multiplexing (`hexaqueue-server`, `hexaqueue-cli`)**:
  * Server-Sent Events (SSE) log streaming adapter with multi-consumer channel multiplexing.
  * Live log tailing in the CLI via `hq logs --follow` with zero-delay chunk buffering.
* **Containerized Execution Adapters (`hexaqueue-worker`)**:
  * Pluggable container execution adapters for Docker, Podman, and Apptainer (Singularity).
  * Enforced container rootless execution, user namespace mapping, and volume isolation.
* **Vulnerability & Security Gate Scanner (`hexaqueue-scanner`)**:
  * Integrated Trivy and Grype static vulnerability and secret analysis adapters.
  * Automated security gating blocking compromised images and non-compliant execution collateral.
* **Free-Tier Limits & Resource Clamping (`hexaqueue-core`)**:
  * Enforced CPU, memory, and concurrency rate limits for unprivileged free-tier tenants.
  * Clamped budget accounting preventing multi-tenant resource starvation.
* **Universal Agent Guardrails Integration**:
  * Upgraded governance engine to `hexaqual>=0.5.0` with universal `.agents/` rules, workflows, and skills synchronization.
  * Configured positive administrative elevation rule (`.agents/rules/hexaqueue-elevation.md`).

## v0.3.0 (2026-09-17)

### Highlights & Features
* **CLI Output Formatting Alignment (`hexaqueue-cli`)**:
  * Unified `-f` / `--format` flag supporting `table`, `json`, `markdown`, `plain`, and `rich` formats.
  * Standardized `CliPresenter` handling tabular and tree formatting with column truncation and ANSI auto-stripping in non-interactive terminals.
  * Aligned `--format` across `hq run submit`, `hq run list`, `hq workflow submit`, `hq workflow status`, and `hq workflow list`.
* **Distributed Split/Join Barrier Resolution (`hexaqueue-workflow`)**:
  * Implemented `SplitJoinBarrierPort` and `GrpcSplitJoinBarrierAdapter` integrating `hexastack-grpc` with `hexaflow>=0.3.0` dynamic steps (`@wf.map_step`).
  * Added partition state tracking (`BarrierPartition`, `BarrierResolutionSummary`, `BarrierState`) with sub-step fan-out, dynamic parallel execution, and barrier checkpoint synchronization.
  * Robust error propagation and partial partition recovery inside `HexaqueueDistributedEngine`.
* **Hypothesis State Machine Fuzzing for Job Preemption (`hexaqueue-core`)**:
  * Implemented `JobPreemptionStateMachine` modeling arbitrary transitions across `SUBMITTED`, `PENDING`, `RUNNING`, and `DONE` states with preemption signals (`TerminalOutcome.PREEMPTED`).
  * Validated checkpoint state preservation and re-queue recovery invariants across spot termination and cluster preemption events.
  * Verified pure mathematical roll-up of `compute_run_state` and `compute_run_outcome`.
* **Dependency & Ecosystem Upgrades**:
  * Upgraded dependencies to `hexastack-*>=0.6.0`, `hexaflow>=0.3.0`, and `hexaqual[all]>=0.4.0`.
  * Synchronized workspace and all 13 subpackages to `v0.3.0`.

## v0.2.0 (2026-09-16)

### Highlights & Features
* **Native Hexaflow Cluster Scheduler Adapter (`hexaqueue-workflow`)**:
  * Implemented `HexaqueueDistributedEngine` conforming to `hexaflow.ports.WorkflowEnginePort` for executing workflows across distributed Hexaqueue worker clusters.
  * Supports lifecycle controls: `run`, `run_async`, `resume`, `resume_async`, `restart`, `restart_async`, `abort`, and `abort_async`.
  * Support for DAG split stage concurrent job dispatches (`CONCURRENT_ALL`, `CONCURRENT_FAIL_FAST`), checkpoint persistence, and automatic reverse compensation unwinding.
* **Distributed Artifact Staging via StoragePort**:
  * Added `StoragePortArtifactStagingAdapter` implementing `ArtifactStagingPort` using `hexastack_core.ports.storage.StoragePort`.
  * Configurable payload offloading (>64KB threshold) with SHA256 integrity digest verification, JSON serialization, and pickle fallback.
  * Preserves `ArtifactReference` envelopes inside `CheckpointRecord.output_payload` for transparent restoration across distributed worker nodes.
* **CLI Workflow Management Subcommands (`hq workflow`)**:
  * Added `hq workflow submit` for declarative workflow YAML submission with custom parameters and execution monitoring.
  * Added `hq workflow status` for run inspection, phase tracking, and step duration diagnostics.
  * Added `hq workflow resume` and `hq workflow abort` for interactive distributed workflow lifecycle control.
* **Governance & Quality Gates**:
  * Upgraded workspace to consume standardized `hexaqual` pre-commit hooks (`hexaqual-sanity`, `hexaqual-architecture`).
  * Full hexagonal boundary isolation with zero leaks from `infra/` to `adapters/`.
  * Maintained >90% test coverage across all workflow and CLI components with 100% unit test parity.

## v0.1.0 (2026-09-07)

### Highlights & Features
* **Modular Monorepo Architecture**: 13 cohesive, decoupled hexagonal architecture packages (`hexaqueue-core`, `hexaqueue-cli`, `hexaqueue-server`, `hexaqueue-worker`, `hexaqueue-collateral`, `hexaqueue-scanner`, `hexaqueue-monitor`, `hexaqueue-dashboard`, `hexaqueue-github-runner`, `hexaqueue-gitlab-runner`, `hexaqueue-kueue`, `hexaqueue-workflow`, and `hexaqueue` umbrella).
* **Core Kernel & State Machine Rollup**: Deterministic state progression for leaf jobs (`SUBMITTED` -> `BLOCKED` -> `PENDING` -> `RUNNING` -> `DONE`) and aggregated root runs (`SUBMITTED`, `BLOCKED`, `RUNNING`, `DONE`) with terminal outcomes (`COMPLETED`, `FAILED`, `CANCELLED`, `TIMED_OUT`, `PREEMPTED`).
* **DAG Dependency & Cycle Engine**: Kahn's algorithm topological sorting with cycle detection and rich edge trigger rules (`AFTER_OK`, `AFTER_NOT_OK`, `AFTER_ANY`, `AFTER_CORR`).
* **Hierarchical Job Groups & Parameter Sweeps**: Arbitrary recursive group nesting with variable inheritance, template interpolation (`{{ var }}`), explicit sequences (`params`), and Cartesian product matrix sweeps (`matrix`).
* **Content-Addressable Collateral (CAS)**: Local filesystem CAS staging at `~/.hexaqueue/collateral` with streaming SHA256 integrity verification, quarantine states, and automatic retention tiers.
* **Hexagonal Ports & Zero-Cost Developer Loop**: Comprehensive abstract port interfaces for queueing, runtime execution, isolated storage, budget accounting, and log streaming with zero-dependency local adapters and `FREE_TIER` resource clamping ($0 cloud spend).
* **Realistic Example Applications**: End-to-end batch ETL pipeline (`examples/data-pipeline`) and stochastic multi-regime Monte Carlo simulation (`examples/monte-carlo`) with programmatic Python DAG builders and CLI collateral scripts.
* **Developer Experience CLI (`hq`)**: Local developer commands for run submission, status monitoring, and log streaming.
* **360° Quality Rigor**: >90% branch test coverage, Google-style docstrings with `Notes/Architectural Intent:`, 1:1 unit test parity enforcement, Hypothesis property-based fuzzing, and hardened multi-tier CI/CD pipelines.
