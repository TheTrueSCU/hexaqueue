# GitHub Action: Setup Hexaqueue Cloud Mesh

`TheTrueSCU/hexaqueue` provides a first-party GitHub Action (`action.yml`) for zero-trust SSH tunneling, `$RUNNER_TEMP` credential hydration, and automatic `post:` lifecycle cleanup.

## Minimal Permissions

```yaml
permissions:
  contents: read
```

## Version Pinning Guidance

- **Floating major tag** (recommended for automatic patch/minor fixes): `uses: TheTrueSCU/hexaqueue@v0` (or `@v1` once `1.0.0` is tagged).
- **Immutable commit SHA** (recommended for high-assurance supply-chain pinning): `uses: TheTrueSCU/hexaqueue@<full-40-char-sha> # v0.13.0`.

## Inputs & Outputs

### Inputs

| Input | Default | Description |
|---|---|---|
| `cluster-env` | `""` | Multi-line secret payload (`secrets.HEXAQUEUE_ENV`). Written to `$RUNNER_TEMP/hexaqueue-cluster.env` (`0600`)—never `$PWD/.env`—with `::add-mask::` applied to `*_TOKEN`, `*_KEY`, `*_SECRET`, `*_PASSWORD`, and `*_B64` values. |
| `version` | `">=0.12.0"` | `hexaqueue` version specifier installed when `hq` is not already present. |
| `probe-only` | `"false"` | Probe cluster readiness and immediately close the tunnel before step completion. |
| `auto-tunnel` | `"true"` | Automatically discover reachable fleet nodes and establish the SSH background tunnel. |
| `step-summary` | `"true"` | Emit fleet topology and cluster readiness table to `$GITHUB_STEP_SUMMARY`. |
| `local-only` | `"false"` | Bypass discovery/tunneling and force local runner fallback (`cluster_ready=false`). |

### Outputs & Exported Environment

- `cluster-ready` / `cluster_ready`: `"true"` if a cloud controller passed `/health/ready`, else `"false"`.
- `cluster-host` / `cluster_host`: Selected controller hostname/IP (or empty).
- `HEXAQUEUE_RUN_ID_FILE` & `HEXAQUEUE_SESSION_ID_FILE`: Automatically exported to `$GITHUB_ENV` under `$RUNNER_TEMP` if not already set.

## Automatic `post:` Lifecycle Cleanup

The action uses a thin `node20` shim (`post-if: always()`) delegating to Python. On job completion, failure, timeout, or cancellation:
1. In `mode: sync` *(default)*, any remaining `HEXAQUEUE_RUN_ID_FILE` or `HEXAQUEUE_SESSION_ID_FILE` is cancelled via `cancel_orphaned_workload.py`.
2. In `mode: async`, active remote runs/sessions are **not** cancelled on exit so the cluster can finish and invoke the outbound GitHub callback.
3. Any active `hq cluster tunnel` is stopped via `hq cluster tunnel --stop`.

---

## Async Mode (`mode: async`) Reference Workflows (ADR-009)

### 1. Direct GitHub Check Run (`checks: write` via GitHub App)

```yaml
jobs:
  submit-cloud-ci:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      checks: write
    steps:
      - uses: actions/checkout@v4
      - uses: TheTrueSCU/hexaqueue@v0
        with:
          cluster-env: ${{ secrets.HEXAQUEUE_ENV }}
          mode: "async"
      - name: Submit async Hexaqueue workload
        run: uv run hexaqual mutate run -a --cluster hexaqueue
```

`hexaqueue-server` creates an `in_progress` Check Run on `head_sha` at submission, cancels any superseded in-flight runs for the same PR, and updates the Check Run (`completed` + `success`/`failure`/`cancelled`) via its durable SQLite outbox.

### 2. Two-Phase `repository_dispatch` (`ci.yml` → `ci-finalize.yml` with `ci-success`)

Downstream repositories can reuse the first-party companion action `TheTrueSCU/hexaqueue/.github/actions/finalize-async@v0`, which queries `GET /repos/{owner}/{repo}/actions/runs/{gh_run_id}/jobs` directly from GitHub's API (never trusting forwarded payload fields alone per ADR-009) and posts the unified `ci-success` Commit Status:

```yaml
# .github/workflows/ci-finalize.yml
on:
  repository_dispatch:
    types: [hexaqueue-run-completed]

permissions:
  actions: read
  statuses: write

jobs:
  ci-success:
    name: CI Success (All Required Checks)
    runs-on: ubuntu-latest
    steps:
      - uses: TheTrueSCU/hexaqueue/.github/actions/finalize-async@v0
```
