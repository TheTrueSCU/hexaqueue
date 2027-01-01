# Architectural Decision Records (ADRs)

> This document maintains the persistent, immutable architectural decisions, foundational invariants, and rejected alternatives for **Hexaqueue**. Consult this record before proposing architectural changes to prevent architectural drift across sessions and context compressions.

---

## Index of Architectural Decisions

- [ADR-001: Strict Hexagonal Layer Boundaries & Multi-Package Monorepo Topology](#adr-001-strict-hexagonal-layer-boundaries-multi-package-monorepo-topology)
- [ADR-002: Dual-Implementation Oracle Verification for Job DAGs & State Transitions](#adr-002-dual-implementation-oracle-verification-for-job-dags-state-transitions)
- [ADR-003: Cloud-Agnostic Elasticity & Dollar-Denominated Budget Accounting](#adr-003-cloud-agnostic-elasticity-dollar-denominated-budget-accounting)
- [ADR-004: Anti-Fake-Pass Exercise Gates & Strict Test Symmetry](#adr-004-anti-fake-pass-exercise-gates-strict-test-symmetry)
- [ADR-005: Hexaqual Governance, Gate Audits & Anti-Drift Documentation](#adr-005-hexaqual-governance-gate-audits-anti-drift-documentation)
- [ADR-006: Monorepo PEP 420 Namespace Package Traversal & Single-Pass Distributed CI Slicing](#adr-006-monorepo-pep-420-namespace-package-traversal-single-pass-distributed-ci-slicing)
- [ADR-007: Zero-Trust OpenSSH Confinement and Ephemeral Git Worktree Isolation for Distributed Test Execution](#adr-007-zero-trust-openssh-confinement-and-ephemeral-git-worktree-isolation-for-distributed-test-execution)
- [ADR-008: Elastic Scale-to-Zero Worker Pool Governed by an Always-On Controller](#adr-008-elastic-scale-to-zero-worker-pool-governed-by-an-always-on-controller)
- [ADR-009: Async GitHub Actions Mode, Durable Outbound Callback Outbox & ADR-007 Trust Boundaries](#adr-009-async-github-actions-mode-durable-outbound-callback-outbox-adr-007-trust-boundaries)
- [ADR-010: Bitmask RBAC Roles, Scoped Bot Tokens & Alembic Schema Migrations](#adr-010-bitmask-rbac-roles-scoped-bot-tokens-alembic-schema-migrations)
- [ADR-011: Fail-Closed GitHub Actions OIDC Submission Attribution](#adr-011-fail-closed-github-actions-oidc-submission-attribution)
- [ADR-012: Tailscale Serve & Tag-Scoped ACL Zero-Trust Control Plane](#adr-012-tailscale-serve-tag-scoped-acl-zero-trust-control-plane)

---

## ADR-001: Strict Hexagonal Layer Boundaries & Multi-Package Monorepo Topology

### Context
Hexaqueue is a cloud-agnostic HPC batch scheduler and distributed job orchestrator modernizing traditional HPC schedulers (LSF, SGE, Slurm) with cloud-native elasticity. Because the system supports varied execution planes (local workstations, rootless OCI containers, Kubernetes Kueue, AWS/GCP Batch deference), mixing infrastructure dependencies into scheduling and DAG evaluation logic creates tight coupling and makes local hermetic testing impossible.

### Decision
1. **Pure Domain Center (`domain/`)**:
   - Zero framework, runtime, or infrastructure dependencies.
   - Contains pure data models (`JobSpec`, `RunSpec`, `ResourceRequirements`), acyclic graph evaluation (`JobDagEngine`), parameter matrix compilers (`GroupExpansionEngine`), and lifecycle state machines (`compute_run_state`, `compute_run_outcome`).
   - Domain logic must remain synchronous and deterministic wherever possible.
   - All domain exceptions inherit from `HexaqueueError`.
2. **Ports as Inversion Boundaries (`ports/`)**:
   - `JobQueuePort`: Abstract task enqueueing, dequeueing, and priority indexing.
   - `SchedulerControllerPort`: Central pipeline submission and status aggregation.
   - `StorageVolumePort`: Isolated scratch storage allocation and ephemeral cleanup.
   - `ExecutionRuntimePort`: Subprocess and containerized process execution.
   - `BudgetAccountingPort`: Real-time dollar-denominated budget tracking, burn rate caps, and spot instance arbitration.
   - `LogStreamPort`: Chunked stdout/stderr real-time streaming.
3. **Adapters Implement Ports (`adapters/`)**:
   - External transports and runtimes (POSIX subprocesses, in-memory queues, Redis, K8s Kueue, S3/GCS) implement ports. Adapters never import from `infra/` or sibling adapters.
4. **Enforcement**:
   - Strict layer boundaries are continuously validated via `import-linter` contracts (`.importlinter`) and `hexaqual parity architecture`.

### Rejected Alternatives
- *Direct Kubernetes / Redis coupling in domain logic*: Rejected because it destroys local $0-spend offline development and makes unit testing require live infrastructure.
- *Single Monolithic Package*: Rejected in favor of explicit modular packages (`hexaqueue-core`, `hexaqueue-worker`, `hexaqueue-server`, `hexaqueue-kueue`, etc.) with clear workspace dependency graphs.

---

## ADR-002: Dual-Implementation Oracle Verification for Job DAGs & State Transitions

### Context
HPC scheduling and workflow DAGs must execute dependency trees (e.g. `AFTER_OK`, `AFTER_NOT_OK`, array job expansions) without deadlocks or missed runs. Subtle corner cases in graph topological sorting or state transition handling cause hung clusters and silent execution drops.

### Decision
1. **Hypothesis Property-Based State Machine Testing**:
   - Complex state transitions and graph topological ordering are verified using Hypothesis state machines.
2. **Dual-Implementation Oracle Verification**:
   - Optimized graph evaluation and scheduling algorithms are cross-evaluated against naive, mathematically verifiable reference graph models ($f_{\text{prod}}(x) \equiv f_{\text{oracle}}(x)$).
3. **Property Verification in CI**:
   - Property tests run in `Stage 3: hypothesis-fuzzing` on pull requests to catch edge-case regressions before merge.

### Rejected Alternatives
- *Unit-test-only verification*: Standard hand-crafted unit tests test known happy paths and miss boundary cycles in dynamic DAG generation.

---

## ADR-003: Cloud-Agnostic Elasticity & Dollar-Denominated Budget Accounting

### Context
Traditional HPC schedulers operate on static, permanently provisioned clusters with fixed node counts, resulting in high idle costs or long wait queues. Conversely, naive cloud elasticity can cause runaway cloud bills.

### Decision
1. **Scale-to-Zero and Scale-from-Zero**:
   - Compute runtimes spin up on demand (via `hexaqueue-kueue`, Kubernetes cluster autoscaling, Karpenter, or cloud batch fleets) and terminate immediately when queues drain.
2. **Dollar-Denominated Budget Guards (`BudgetAccountingPort`)**:
   - Workloads and tenant projects enforce real-time dollar-denominated budget tracking and burn-rate caps.
   - When budgets approach limits, the scheduler automatically shifts workloads to Spot/Preemptible instances or local workstation runtimes ($0 cloud spend developer loops).
3. **Hermetic Collateral Volumes**:
   - Fragile, shared network mounts (NFS) are replaced with content-addressable collateral isolation (`hexaqueue-collateral`) and rootless container mounts.

### Rejected Alternatives
- *Static cluster over-provisioning*: Inefficient and expensive in modern hybrid and multi-cloud environments.
- *Unconstrained auto-scaling without financial governance*: High risk of accidental runaway cloud spending.

---

## ADR-004: Anti-Fake-Pass Exercise Gates & Strict Test Symmetry

### Context
CI suites that silently pass when 0 tests are executed or when assertion statements have side effects undermine software reliability.

### Decision
1. **Anti-Fake-Pass Exercise Gate**:
   - The test runner enforces non-zero test execution. Tests matching filter criteria must exist and execute; passing an empty suite is an error unless `--allow-empty` is explicitly passed.
2. **1:1 Test Symmetry Parity**:
   - Every production module in `packages/<pkg>/src/` requires a matching `packages/<pkg>/tests/unit/` test file and `__init__.py`.
   - Verified via `hexaqual parity test` during `hexaqual sanity`.
3. **Side-Effect-Free Test Assertions**:
   - Return values must be bound to variables prior to assertions (e.g., `result = queue.pop(); assert result is not None`) to satisfy static analysis and CodeQL rules.

### Rejected Alternatives
- *Allowing empty test passes in CI*: Masks test configuration errors and misnamed glob patterns.

---

## ADR-005: Hexaqual Governance, Gate Audits & Anti-Drift Documentation

### Context
Documentation and quality gates frequently drift over time as packages evolve, resulting in outdated references, silent gate skipping, and AI context amnesia.

### Decision
1. **Pinned Composite Actions**:
   - All CI workflows use immutable commit SHAs for composite actions (`TheTrueSCU/hexaqual@7cf620ad2e1f82f7d1aa115fe76b502679108530 # v0.15.0`).
2. **Automated Quality Gate Auditing**:
   - Every CI quality gate run executes `uv run hexaqual sanity --audit-gates`, verifying that all 10 canonical gates remain active.
3. **Anti-Drift Documentation Linter**:
   - CI executes `uv run hexaqual docs drift` to ensure package counts, versions, and CLI flags described in documentation stay synchronized with code.
4. **AI Agent Re-Anchoring**:
   - `hexaqual-reanchoring.md` is synced into `.agents/rules/` and re-anchors coding assistants against `docs/decisions.md` upon context compaction or architectural proposals.

### Rejected Alternatives
- *Manual gate verification*: Prone to human error and silent gate attrition.
- *Mutable action tags (`@main`, `@v0`) in CI*: Vulnerable to supply-chain attacks and breaking upstream changes.

---

## ADR-006: Monorepo PEP 420 Namespace Package Traversal & Single-Pass Distributed CI Slicing

### Context
In Python monorepos containing multiple independent subpackages that share standardized internal directory conventions (e.g. `packages/<pkg>/tests/unit/domain/test_models.py`), Pytest's default module resolution stops directory traversal at the first parent folder lacking an `__init__.py`. Because `packages/<pkg>/` is a standalone distribution package rather than an importable sub-package, Pytest defaults to treating `tests` as the top-level package root, assigning all subpackages the identical module path `tests.unit.domain.test_models`. When collecting the entire repository at once, Python caches the first imported module in `sys.modules`, causing Pytest to attribute tests to the wrong subpackage and crash with `(no match in any of [<Module test_models.py>])`.

Additionally, running a separate "distributed test slicing" job in CI alongside standard in-process test runs duplicated test execution cycles without replacing in-process test scheduling.

### Decision
1. **PEP 420 Namespace Package Traversal**:
   - Enforce `consider_namespace_packages = true` in root `pyproject.toml` (`[tool.pytest.ini_options]`). This instructs Pytest to traverse namespace packages through `packages/` to the workspace root, assigning globally unique module names (`packages.<pkg>.tests.unit.domain.test_models`) and eliminating cross-package shadowing.
2. **Worker Command Hardening**:
   - Explicitly pass `"--import-mode=importlib"` and `"-o", "consider_namespace_packages=true"` in `_build_slice_cmd` across all worker providers (local subprocess and container).
3. **Single-Pass CI Dogfooding**:
   - Consolidate CI pipeline execution: `test-suite` cold-boots the local Hexaqueue controller daemon and schedules the entire workspace test suite natively via `uv run hexaqual test run -U --profile ci`, completely replacing duplicate in-process xdist jobs.

### Rejected Alternatives
- *Subpackage-specific test file naming prefixes (e.g. `test_server_models.py`)*: Burdensome and breaks 1:1 test symmetry parity rules enforced by `hexaqual parity test`.
- *Retaining duplicate CI pipeline stages*: Inefficient duplicate resource consumption; running tests exclusively via Hexaqueue guarantees true production dogfooding.

---

## ADR-007: Zero-Trust OpenSSH Confinement and Ephemeral Git Worktree Isolation for Distributed Test Execution

### Context
Distributed test execution in CI/CD pipelines requires running test suites across remote worker nodes (e.g., cloud spot fleets or high-core bare-metal instances). However, allowing CI runners or external clients SSH access with shell or arbitrary command execution privileges presents severe security and stability risks:
1. **Remote Host Mutation**: Ephemeral CI jobs or untrusted PRs could execute malicious commands, mutate system configurations, tamper with host daemons, or alter local code checkouts.
2. **Persistent State Contamination**: Running tests in the repository working directory on a remote node pollutes git tracking, leaves behind uncommitted artifacts and dirty caches, and leads to non-reproducible test flake across runs.
3. **Privilege Creep**: Defaulting to administrative accounts (such as `ubuntu` or root) gives CI runners unnecessary access to system facilities.

### Decision
1. **Zero-Trust OpenSSH Confinement (`hexaqueue-ci`)**:
   - Provision a dedicated, unprivileged system account (`hexaqueue-ci`) with `/bin/false` login shell, no sudo privileges, and zero write permissions to system services or repository roots.
   - Lock down SSH key authentication using OpenSSH `authorized_keys` forced directives:
     ```ssh-config
     command="/bin/false",no-pty,no-agent-forwarding,no-X11-forwarding,permitopen="localhost:8000",permitopen="127.0.0.1:8000" <ci_public_key>
     ```
   - Remote client connections are restricted to local port forwarding (`-L 8000:localhost:8000 -N`). Any attempt to allocate a PTY, execute shell commands, or forward to unauthorized ports fails with exit code 1.
2. **Detached Ephemeral Git Worktree Isolation**:
   - Every distributed test slice executes inside an isolated, ephemeral git worktree created under `/tmp/hexaqueue/runs/<session_id>/slice-<N>` branching from a read-only git object cache.
   - Computations execute on ephemeral disk space without altering the host's primary working tree or git indices.
3. **Guaranteed Teardown & Garbage Collection**:
   - Upon session completion (success, failure, or cancellation), all slice worktrees are forcefully purged (`git worktree remove --force`), ensuring zero state mutation on the host node.
4. **Immutable Controller Plane**:
   - The central Hexaqueue controller daemon runs as a managed system service (systemd) pinned to an immutable release artifact, listening strictly on `localhost:8000`.
5. **Provider-Agnostic Secret & User Standardization**:
   - Standardize on `HEXAQUEUE_CLUSTER_HOST` and `HEXAQUEUE_SSH_USER` (defaulting to `hexaqueue-ci`). Deprecate and drop vendor-specific variables (`OCI_HOST`, `OCI_USER`).

### Rejected Alternatives
- *Direct SSH command execution (`ssh user@host "pytest ..."`)*: Rejected due to catastrophic security exposure and inability to throttle, track, or sandbox remote workloads.
- *Defaulting to administrative accounts (`ubuntu`)*: Rejected under the principle of least privilege; a compromised CI token must never yield root or sudo access.
- *Shared workspace on remote host*: Rejected because concurrent runs or dirty state mutations create non-reproducible test failures.

### ADR-007 Amendment: Worker Ingress on Private VNIC
To enable internal, scale-to-zero pool workers to communicate with the controller without exposing cluster control planes to the public internet, ADR-007 §4 is amended as follows:
- `127.0.0.1:8000`: Client ingress strictly confined to the restricted SSH tunnel from authorized CI runners or local developer shells. Unchanged.
- `<private VNIC IP>:8001`: Internal worker-only API (registration, heartbeats, slice leasing, report aggregation). Reachable strictly within the private VCN via the `worker-nsg`, authenticated via a shared ephemeral pool join token retrieved from OCI Vault using OCI Instance Principals.

---

## ADR-008: Elastic Scale-to-Zero Worker Pool Governed by an Always-On Controller

### Context
Hexaqueue's remote test execution on Oracle Cloud Infrastructure (OCI) previously operated on a single static VM (`129.146.115.79`, A1.Flex 4 OCPU / 24 GB) running 24/7, executing all slices as local subprocesses with workspace collateral persisted on the controller's local disk. While Hexaqueue already defined core elasticity ports (`InstancePoolGovernorPort`, `OciInstancePoolAdapter`, `PresignedStoragePort`, `FreeTierGovernorPort`), this infrastructure did not exercise or dogfood dynamic scaling, multi-node scheduling, or budget accounting in production.

To validate Hexaqueue under authentic production conditions while remaining strictly within the monthly Always-Free allowance (3,000 OCPU-hours and 18,000 GB-hours) on a Pay-As-You-Go (PAYG) or trial account, the cluster must evolve into an elastic, self-managed scale-to-zero architecture governed by an always-on coordinator.

### Decision
1. **Always-On Coordinator Node (1 OCPU / 6 GB)**:
   - Resize the permanent controller VM to 1 OCPU / 6 GB. It acts as the cluster scheduler, lease manager, and local slice worker for single-slice or low-depth runs, ensuring CI never blocks or fails back to local execution if cloud instance pool provisioning fails.
2. **Scale-to-Zero Worker Pool in Private VCN**:
   - Worker nodes are provisioned dynamically in a private VCN subnet (zero public IPs) via OCI Instance Pools governed by `InstancePoolGovernorPort`.
   - Workers boot on demand when queue depth exceeds controller capacity, and scale down to zero after a configurable warm idle period (e.g. 15 minutes).
3. **Object Storage Collateral & Coverage Distribution**:
   - Workspace bundles (CAS collateral) and final coverage artifacts are transferred via OCI Object Storage using short-lived Pre-Authenticated Requests (PARs) via `PresignedStoragePort` and `CollateralServicePort`. Workers never mount shared file systems or require incoming SSH connections.
4. **Pull-Based Slice Scheduling**:
   - Worker nodes authenticate via an instance pool join token read from OCI Vault using instance principals, register with the controller over `<private VNIC IP>:8001`, and long-poll to lease slices. Slices are weighted and leased proportionally to worker OCPUs with heartbeat-based lease expiration and automatic requeueing.
5. **Month-to-Date Hour-Budget Governance**:
   - Budget governance (`FreeTierGovernorPort`) tracks accumulated month-to-date OCPU-hours and GB-hours rather than instantaneous vCPU count. The governor refuses scale-out requests when projected usage approaches the safety-margined monthly free ceiling (~2,270 burst OCPU-h remaining after controller baseline).
6. **Vertical Scaling per Worker Node**:
   - Because Always-Free block storage is capped at 200 GB (~47 GB minimum boot volume per instance = ~4 instances max: 1 controller + 3 workers), bursting capacity scales vertically (larger A1.Flex shapes with 4–8 OCPU per worker) before adding additional worker nodes.
7. **Graceful Fallback on Capacity Errors**:
   - If OCI returns `Out of host capacity`, a provisioning timeout occurs, or the budget governor throttles scale-out, the scheduler automatically dispatches slices back to the controller's local execution runtime.

### Rejected Alternatives
- *Direct SSH Fan-Out to Workers*: Rejected because workers reside in private subnets without public IPs; managing dynamic SSH tunnels to ephemeral worker nodes is fragile and increases latency.
- *Push-Based Work Distribution via Controller-Initiated SSH*: Rejected because it violates ADR-007 least-privilege trust direction and requires baking host SSH keys into images.
- *Object Storage Polling as Queue*: Rejected because polling high-frequency tasks over S3/OCI Object Storage introduces multi-second latency and rapidly exhausts monthly request allowances.
- *Exposing Controller API Publicly*: Rejected because exposing cluster execution control planes to the public internet violates ADR-007 zero-trust boundaries.
- *Static 4 OCPU Always-On VM*: Rejected because it wastes compute budget during idle hours and fails to dogfood Hexaqueue's native autoscaling, state machines, and failover logic.

---

## ADR-009: Async GitHub Actions Mode, Durable Outbound Callback Outbox & ADR-007 Trust Boundaries

### Context
In synchronous CI mode (`mode: sync`), GitHub Actions runners remain allocated and idle while polling a remote Hexaqueue cluster over the SSH tunnel—consuming GitHub Actions runner minutes and hitting the 6-hour job wall-clock ceiling on long mutation or property-testing sweeps. Decoupling submission from execution requires an asynchronous submission mode (`mode: async`) where the GitHub Actions job submits the workload with correlation metadata and exits `0` immediately, while `hexaqueue-server` reports completion back to GitHub.

### Decision
1. **Explicit `mode: sync | async` Action Contract**:
   - `mode: sync` *(default)* preserves zero-extra-auth live log streaming and direct job pass/fail exit codes.
   - `mode: async` exports `HEXAQUEUE_ACTION_MODE=async` and GitHub correlation context (`repository`, `head_sha`, `run_id`, `pr_number`), submits the workload, and exits `0` once accepted by the controller. In `async` mode, the `post:` hook closes the temporary SSH tunnel without cancelling the active remote run/session.
2. **Durable Outbound Callback Outbox (`CallbackOutboxPort`)**:
   - Outbound completion callbacks (GitHub Check Runs via `checks: write`, or `repository_dispatch` events `hexaqueue-run-completed` for `ci-part-1` → `ci-part-2` workflows) are persisted in a restart-safe SQLite outbox with deterministic idempotency keys (`<run_id>:<terminal_status>`) and exponential backoff retry.
3. **PR `head_sha` Deduplication & Superseded-Run Cancellation**:
   - When a new `async` run is registered for `(repository, pr_number)` with a newer `head_sha`, any earlier in-flight Hexaqueue runs for that PR with a different `head_sha` are automatically cancelled to prevent wasted cluster capacity.
4. **ADR-007 Security & Trust Boundary Invariants**:
   - **Zero-Secret Persistence**: GitHub App installation tokens or scoped PATs (`checks: write` / `contents: write`) are resolved strictly at delivery time from runtime environment/vault and are never written to the SQLite outbox or logs.
   - **Tamper-Proof Two-Phase Verification**: In `repository_dispatch` (`ci-part-1` → `ci-part-2`) workflows, `ci-part-2` must query `GET /repos/{owner}/{repo}/actions/runs/{run_id}/jobs` directly from GitHub's API rather than blindly trusting forwarded `client_payload` fields before posting a unified `ci-success` Commit Status (`statuses: write`).

### Rejected Alternatives
- *Best-Effort Fire-and-Forget HTTP Callback*: Rejected because a controller restart or transient GitHub 5xx during a long sweep would permanently strand PR checks in `in_progress`.
- *Storing GitHub Tokens in JobSpec/Outbox Rows*: Rejected because persisting bearer credentials in SQLite or job metadata violates ADR-007 secret-hygiene boundaries.

---

## ADR-010: Bitmask RBAC Roles, Scoped Bot Tokens & Alembic Schema Migrations

### Context
As Hexaqueue evolved into a multi-user control plane with an operator console, CLI workstation contexts, and automated CI bots, coarse single-role checks could not separate `Team Lead`, `FinOps`, `Auditor`, and `Viewer` permissions or enforce server-side redaction of cloud-native topology labels (`csp.inspect_native`).

### Decision
1. **Bitmask `Role(IntFlag)` & Granular Permissions**:
   - Model roles using `Role(IntFlag)` bitmasks and 54 dot-notation permissions (`*.read.own`, `*.read.any`, `csp.inspect_native`, etc.), evaluated through `RbacPolicyPort` with optional OPA/OpenFGA and OpenFeature integration.
2. **Server-Enforced DTO Redaction**:
   - Strip or normalize cloud-native provider identifiers unless the active principal holds `csp.inspect_native`.
3. **Versioned `hexastack-db` Migrations**:
   - Manage RBAC, external identity (`hxq_principal_external_identities`), and CLI/workstation session (`hxq_cli_sessions`) schema evolution via `hexastack-db` Alembic migrations (`0001`–`0003`) across SQLite and Oracle ADB.

### Rejected Alternatives
- *Client-side tab hiding without server enforcement*: Rejected because API callers could still query unredacted DTOs directly.

---

## ADR-011: Fail-Closed GitHub Actions OIDC Submission Attribution

### Context
CI-submitted runs previously defaulted to `"default"` ownership because trusting unverified `GITHUB_ACTOR` / `HEXAQUEUE_GH_ACTOR_ID` headers or environment variables would allow any caller to spoof another developer's identity.

### Decision
1. **Required Cryptographic OIDC JWT**:
   - `pytest-hexaqueue` and `hexaqueue-cli` request a short-lived GitHub Actions OIDC JWT (`id-token: write`) and pass it via `X-Hexaqueue-GitHub-OIDC` (never forwarding `GITHUB_TOKEN`).
2. **Fail-Closed Verification & External Identity Resolution**:
   - `hexaqueue-server` verifies the OIDC JWT (`iss`, `aud`, `exp`, `repository`, `actor_id`) against `HEXAQUEUE_GITHUB_OIDC_ALLOWED_REPOS` using `hexastack-auth`'s `GitHubActionsOidcAdapter` and maps `actor_id` via `ExternalIdentityResolverPort`, failing closed when absent, expired, forged, or outside the repository allowlist.

### Rejected Alternatives
- *Trusting `HEXAQUEUE_GH_ACTOR_ID` env vars*: Rejected due to trivial header/env spoofing.

---

## ADR-012: Tailscale Serve & Tag-Scoped ACL Zero-Trust Control Plane

### Context
Remote operators and workstation CLIs (`hq context`, `hq auth login`) need secure HTTPS access to the controller REST API and NiceGUI dashboard without exposing public ingress ports (`8080`/`443`) on the controller VM.

### Decision
1. **Loopback-Only Service Binding + `tailscale serve`**:
   - Bind the dashboard to `127.0.0.1:8080` and API to `127.0.0.1:8000`, exposing `/` (`:8080`), `/v1` (`:8000/v1`), and `/health` (`:8000/health`) exclusively over Tailscale Serve with Tailscale Funnel disabled.
2. **Direct WireGuard & Tag-Scoped ACLs**:
   - Open UDP `41641` in OCI NSGs for direct peer-to-peer WireGuard connections and enforce `deploy/tailscale/policy.hujson` ACL tags (`tag:hq-controller`, `tag:hq-worker`).

### Rejected Alternatives
- *Public Nginx reverse proxy on port 443*: Rejected because public ingress increases scanning and credential-stuffing exposure.

---

## ADR-013: Multi-Format Wire Serialization & Codec Negotiation

### Context
Worker heartbeats, telemetry batches, and result payloads originally used JSON exclusively, limiting throughput and memory efficiency for high-volume binary/tabular workloads while requiring strict backward compatibility with JSON-only clients.

### Decision
1. **Hexagonal Codec Port (`hexaqueue_core.ports.codec`)**:
   - Define a codec port and domain framing types (`ContentEncoding`, `PayloadContentType`, `DEFAULT_COMPRESSION_THRESHOLD_BYTES`) with adapters for JSON, MessagePack, and Arrow IPC (`hexaqueue_core.adapters.codec.{json,msgpack,arrow_ipc,framing,registry}`).
2. **Threshold-Gated Compression & HTTP Negotiation**:
   - Expose `encode_negotiated_response` and `decode_negotiated_request` in `hexaqueue_server.adapters.api.codec_negotiation` setting `Vary: Accept, Accept-Encoding` and defaulting to `application/json` when clients omit or pass wildcard `Accept` headers.

### Rejected Alternatives
- *Replacing JSON globally with MessagePack*: Rejected because existing REST callers, dashboards, and curl-based debugging rely on JSON fallback.

---

## ADR-014: Automated Daily SRE Log Digestion & External LLM Egress Boundary

### Context
Diagnosing intermittent cross-service anomalies across `hexaqueue`, `hexaqueue-dashboard`, and `hexaqueue-worker` on `hq-primary-vnic` required manual `journalctl` inspection, yet sending raw logs to an external LLM risks leaking bearer tokens, auth headers, query secrets, or IPv4 addresses.

### Decision
1. **Two-Stage Pure-Stdlib Pipeline (`deploy/scripts/log_digest.py`)**:
   - Stage 1 deterministically collects `journalctl` logs (failing closed on timeout/missing binary), scrubs secrets/IPv4s/hex digests via `redact_line`, normalizes error templates (capped at 220 chars), and evaluates `DigestThresholds`.
   - Stage 2 fast-exits with zero API calls when healthy, invoking outbound HTTPS to Gemini Flash (`DEFAULT_MODEL = "gemini-3.8-flash"`, configurable via `--model` / `HEXAQUEUE_DIGEST_MODEL`) only when thresholds are breached or `--weekly` is set.
2. **Single Rolling GitHub Issue**:
   - Upserts comments on a single open tracking issue rather than flooding issue queues.

### Rejected Alternatives
- *Streaming raw `journalctl` output directly to an external LLM*: Rejected due to secret/PII egress risk and unnecessary API spend on quiet days.

---

## ADR-015: Cross-Cloud Compute Spillover (GCP Worker Pool Against OCI Control Plane)

### Context
Running burst workers solely on OCI leaves the cluster exposed to regional capacity shortages (e.g. Ampere A1/A4 out-of-capacity). Adding a GCP Compute Engine Managed Instance Group (MIG) spillover pool against the existing OCI controller, Oracle ADB, and Object Storage CAS provides resilient multi-cloud burst capacity without duplicating the control plane.

### Decision
1. **Zero-Trust Tailscale Mesh Overlay (extends ADR-012)**:
   - Cross-cloud workers join the Tailscale tailnet at boot with ephemeral single-use `tag:hq-worker` auth keys, least-privilege ACLs (`deploy/tailscale/policy.hujson`), and direct WireGuard over UDP `41641`. Neither cloud opens public inbound SSH or HTTP API ports for worker traffic.
2. **External Presigned CAS Access**:
   - GCP spillover workers fetch/upload collateral artifacts over short-lived presigned/signed HTTPS URLs issued by the OCI controller rather than holding static OCI API keys.
3. **Provider-Native Identity & Least Privilege**:
   - OCI workers authenticate via instance principal dynamic group (`hq-worker-dg`); GCP workers run under a dedicated least-privilege service account (`hq-gcp-worker`) with no project-wide owner/editor roles.
4. **Shared OpenTofu Contract & Generalized Bootstrap Template**:
   - `deploy/tofu/gcp/` mirrors `deploy/tofu/oci/`'s key output names (`worker_instance_pool_id`, `worker_private_subnet_id`, `collateral_bucket_name`) and both clouds consume the shared `deploy/tofu/templates/worker_bootstrap.sh` (`cloud_provider = "gcp" | "oci"`). The legacy `deploy/tofu/oci/templates/worker_bootstrap.sh` has been removed after GCP was verified live and all OCI pools migrated to the shared template (PR `#519`).
5. **Gated Spillover & Trace Propagation**:
   - Spillover activation is controlled via OpenFeature / pool priority configuration (`CspProvider`), with distributed traces propagated end-to-end via `hexastack_otel` ambient context headers across controller → GCP worker HTTP/SSE calls.

### Rejected Alternatives
- *Duplicating a second Hexaqueue controller/DB in GCP*: Rejected due to split-brain scheduling state and unnecessary always-on cost.
- *Public IP allowlists or static OCI API keys on GCP VMs*: Rejected in favor of Tailscale ephemeral keys and presigned CAS URLs.
