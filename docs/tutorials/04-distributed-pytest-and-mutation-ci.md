# Tutorial 4: Distributed Pytest & Mutation Testing on GitHub Actions

Run PR unit tests and AST-weighted mutation slices on your Hexaqueue cluster from GitHub Actions using the unified `TheTrueSCU/hexaqueue` `node24` action, fail-closed GitHub OIDC job attribution, and async `ci-finalize.yml` status reporting.

---

## 1. Prerequisites

- A reachable Hexaqueue controller (e.g. via Tailscale Serve at `https://hexaqueue-controller.tail2efbbe.ts.net` or SSH tunnel).
- Repository secret `HEXAQUEUE_ENV` containing controller connection settings (e.g. `HEXAQUEUE_CONTROLLER_URL`, `HEXAQUEUE_API_TOKEN`, or `HEXAQUEUE_SSH_HOST`).
- `HEXAQUEUE_GITHUB_OIDC_ALLOWED_REPOS` configured on the controller (e.g. `TheTrueSCU/*`) and your GitHub account linked in the Dashboard **Profile** modal (see [Tutorial 5](05-zero-trust-operator-console.md)).

---

## 2. Grant OIDC Permissions on Cluster-Connected Jobs

Hexaqueue verifies GitHub Actions submissions fail-closed using a short-lived GitHub OIDC JWT (`X-Hexaqueue-GitHub-OIDC`) mapped to your linked principal in `hxq_principal_external_identities`. Never pass raw `GITHUB_TOKEN` or trust unverified actor headers.

Add `id-token: write` to every job that probes or submits work to the cluster:

```yaml
jobs:
  test-suite:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      id-token: write
```

---

## 3. Probe Cluster Reachability (`cluster-probe`)

Use the `TheTrueSCU/hexaqueue` composite action in `probe` mode so PRs gracefully fall back to local runner execution when the cluster is unreachable or `ci:local-only` is applied:

```yaml
  cluster-probe:
    name: Cluster Discovery Probe
    runs-on: ubuntu-latest
    outputs:
      cluster_ready: ${{ steps.probe.outputs.cluster_ready }}
      ci_mode: ${{ steps.probe.outputs.ci_mode }}
    steps:
      - uses: actions/checkout@v7
      - name: Probe Hexaqueue Cluster
        id: probe
        uses: TheTrueSCU/hexaqueue@main
        env:
          HEXAQUEUE_ENV: ${{ secrets.HEXAQUEUE_ENV }}
        with:
          role: "probe"
          cluster-env: ${{ secrets.HEXAQUEUE_ENV }}
          mode: "auto"
          async-ci: ${{ vars.HEXAQUEUE_ASYNC_CI == 'true' }}
```

---

## 4. Dispatch Distributed Pytest & Mutation Slices

Pass `--hexaqueue` with a repo-scoped `HEXAQUEUE_RUN_ID` (`github-action-${{ github.event.repository.name }}-${{ github.run_id }}-attempt-${{ github.run_attempt }}`) so multiple repositories sharing a controller never collide:

```bash
uv run pytest packages/hexaqueue_server/tests/unit \
  --hexaqueue \
  --hexaqueue-run-id "github-action-${GITHUB_REPOSITORY##*/}-${GITHUB_RUN_ID}-attempt-${GITHUB_RUN_ATTEMPT}" \
  --hexaqueue-wait
```

For AST-weighted mutation testing on PRs, plan changed slices with `TheTrueSCU/hexaqual/.github/actions/mutate-plan` (`slices: "8"`) and dispatch each slice to the cluster.

---

## 5. Control Execution with PR Labels

| Label | Effect |
|---|---|
| `ci:async` | Dispatch mutation slices asynchronously and let `ci-finalize.yml` post the final `ci-success` status on `repository_dispatch: hexaqueue-run-completed`. |
| `ci:sync` | Block the GitHub Actions job until all cluster slices finish. |
| `ci:skip-mutation` | Skip mutation testing (for example, after rebasing a PR whose mutation suite already passed). |
| `ci:local-only` | Bypass the remote cluster and run tests directly on the GitHub Actions runner. |

---

## 6. Scoped `"mine"` Notifications & Finalization

Because `hexaqueue_server` attributes OIDC-verified runs to your linked principal (instead of `"default"`), setting your Dashboard notification scope to **`mine`** delivers alerts only for your own CI runs.

When `ci-finalize.yml` receives `hexaqueue-run-completed`, it finalizes the `ci-success` commit status and posts a PR duration breakdown summary. If Part 1 of `ci.yml` fails after an async mutation run was dispatched, the cleanup step cancels the orphaned run automatically via `.github/scripts/cancel_orphaned_workload.py`.
