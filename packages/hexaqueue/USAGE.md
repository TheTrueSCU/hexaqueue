# Hexaqual Quality Suite & CLI Catalog (`hq` / `hexaqueue`)

> Canonical developer command reference and CLI catalog automatically generated from the complete command hierarchy.

---

## 🏛️ Dogfooding Hexagonal Architecture

`hexaqual` is built strictly according to Hexagonal Architecture design principles:
- **`domain/`**: Pure data contracts (`PrSummary`, `CheckRunFinding`, `ReviewThread`, `OutputFormat`).
- **`ports/`**: Clean interface contracts (`GitHubApiPort`, `GovernancePresenterPort`, `ToolRunnerPort`, `PyPiClientPort`).
- **`adapters/`**: Pluggable presenters (`rich`, `json`, `plain`), subcommands, and runners.
- **`cli/`**: Unified Typer CLI driving adapter (`hexaqual`).
- **`infra/`**: Command dispatchers, handlers, and execution orchestration.
- **`utils/`**: Workspace discovery, AST parsing, and package graph resolvers.

---

## ⚙️ Output Presentation Formats

All inspection commands support `--format / -f`:
- **`auto` (default)**: Automatically outputs interactive ANSI tables/panels when attached to a terminal TTY, and switches to clean, tab-delimited plain text (`TSV`) when standard output is piped into Unix filters (`grep`, `awk`, `cut`, `xargs`, etc.).
- **`rich`**: Interactive Rich tables and color-coded status badges.
- **`json`**: Structured JSON for automation, CI scripts, and AI agents.
- **`plain`**: Machine-readable TSV stream.

---

## 🚀 Unified Root Entrypoint (`hq` (alias: `hexaqueue`))

```text
Usage: hq [OPTIONS] COMMAND [ARGS]...

 Hexaqueue - Cloud-Agnostic HPC Batch Scheduler and Distributed Job
 Orchestrator

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --url,--controller-url        <str>   Remote Hexaqueue controller URL (or    │
│                                       set HEXAQUEUE_CONTROLLER_URL /         │
│                                       HEXAQUEUE_URL).                        │
│ --role                        <str>   Step-down active RBAC role for this    │
│                                       invocation (e.g. viewer, user)         │
│ --install-completion          <bool>  Install completion for the current     │
│                                       shell.                                 │
│ --show-completion             <bool>  Show completion for the current shell, │
│                                       to copy it or customize the            │
│                                       installation.                          │
│ --help                        <bool>  Show this message and exit.            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ submit      Submit a workload run or suite definition file.                  │
│ list        List registered jobs across runs or within a specific run.       │
│ jobs        List registered jobs across runs or within a specific run.       │
│ status      Check status of a run or job.                                    │
│ logs        View stdout and stderr logs for a job.                           │
│ cancel      Cancel an active pipeline run or individual job, or a run group  │
│             subtree.                                                         │
│ hold        Place an administrative hold on a pending job.                   │
│ release     Release an administrative hold on a job back to the queue.       │
│ stat        Display high-level cluster state and backlog statistics.         │
│ nodes       Display compute worker nodes telemetry and accelerator status.   │
│ quota       Inspect hierarchical fair-share tree, historical usage, and      │
│             quota allowances.                                                │
│ top         Interactive live cluster and queue monitoring dashboard.         │
│ exec        Spawn an interactive PTY session inside a running job            │
│             environment.                                                     │
│ attach      Attach an interactive bash shell to a running job.               │
│ why         Explain why a job is currently waiting in the queue.             │
│ explain     Display rich priority math and resource blocker breakdown for a  │
│             job.                                                             │
│ fairshare   Inspect hierarchical fair-share tree, historical usage, and      │
│             decay factors.                                                   │
│ admin       Administrative operations and zero-trust session governance      │
│ auth        Dashboard authentication and credential management               │
│ dashboard   Manage the Hexaqueue dashboard SSH tunnel and open the UI        │
│ cluster     Manage and monitor remote cluster nodes, SSH tunnels, and CSP    │
│             controllers                                                      │
│ context     Manage named remote Hexaqueue cluster contexts                   │
│ rerun       Rerun failed or completed jobs and pipeline runs.                │
│ run         Pipeline run management commands.                                │
│ workflow    Hexaflow distributed workflow orchestration and cluster          │
│             scheduling commands.                                             │
│ suite       Manage and execute hierarchical suite workloads and parameter    │
│             sweeps                                                           │
│ team        Manage teams, M:N memberships, and per-team lead roles           │
│ collateral  Manage, stage, and inspect collateral artifacts and binaries     │
│ node        Inspect worker nodes and establish administrative bastion        │
│             sessions                                                         │
│ server      Manage Hexaqueue central scheduler and HTTP/ASGI API server      │
│ topology    Validate, diff, and plan declarative multi-CSP Hexaqueue         │
│             topologies.                                                      │
│ mcp         Manage and run Hexaqueue Model Context Protocol (MCP) server     │
│ scanner     Malware inspection, antivirus verification, and quarantine       │
│             daemon                                                           │
│ scan        Malware inspection, antivirus verification, and quarantine       │
│             daemon                                                           │
╰──────────────────────────────────────────────────────────────────────────────╯
```

---

## 🛠️ Complete Subcommand Tree Reference

### `hq admin`

```text
Usage: hq admin [OPTIONS] COMMAND [ARGS]...

 Administrative operations and zero-trust session governance

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ session  Manage and audit zero-trust bastion operator access sessions        │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq admin session`

```text
Usage: hq admin session [OPTIONS] COMMAND [ARGS]...

 Manage and audit zero-trust bastion operator access sessions

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ create     Mint an ephemeral zero-trust bastion session and generate         │
│            connection command.                                               │
│ list       Audit and list active unexpired bastion sessions.                 │
│ terminate  Revoke an active bastion session immediately.                     │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq attach`

```text
Usage: hq attach [OPTIONS] {job_id}

 Attach an interactive bash shell to a running job.

 Args:
     job_id: Target running job identifier.
     user: Requesting user identity for RBAC validation.
     admin: Whether explicit administrative elevation is requested.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Convenience alias launching an interactive bash terminal inside the target
 job.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Job ID to attach interactive shell to [required]     │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --user                  -u      <str>   Requesting username                  │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq auth`

```text
Usage: hq auth [OPTIONS] COMMAND [ARGS]...

 Dashboard authentication and credential management

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ rotate-password  Verify existing password and rotate to a confirmed new      │
│                  password.                                                   │
│ login            Authenticate and bind workstation CLI credentials to a      │
│                  Hexaqueue cluster context.                                  │
│ whoami           Show the active (or specified) cluster context, roles, and  │
│                  granted permissions.                                        │
│ logout           Clear stored credentials from a cluster context.            │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq auth Hexaqueue`

```text
Usage: hq auth [OPTIONS] COMMAND [ARGS]...
Try 'hq auth --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such command 'Hexaqueue'.                                                 │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq auth granted`

```text
Usage: hq auth [OPTIONS] COMMAND [ARGS]...
Try 'hq auth --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such command 'granted'.                                                   │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq auth login`

```text
Usage: hq auth login [OPTIONS]

 Authenticate and bind workstation CLI credentials to a Hexaqueue cluster
 context.

 Args:
 cluster: Named cluster context to update or create.
 url: Controller or dashboard URL when creating or updating a context.
 user: Hexaqueue principal ID to authenticate as.
 token: Optional bearer/admin token (wrapped in SecretStr).
 prompt_token: Prompt for a token instead of username/password.
 verify: Verify credentials against the remote server before saving.
 use: Whether to set this context active.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --cluster       -c                       <str>   Target context name         │
│                                                  (defaults to active or      │
│                                                  'default')                  │
│ --url                                    <str>   Remote controller or        │
│                                                  dashboard URL (creates or   │
│                                                  updates context)            │
│ --user          -u                       <str>   Hexaqueue principal         │
│                                                  username                    │
│                                                  [default: default]          │
│ --token                                  <str>   Bearer/admin token (omit to │
│                                                  authenticate interactively) │
│ --prompt-token      --no-prompt-token    <bool>  Prompt interactively for a  │
│                                                  bearer/admin token instead  │
│                                                  of username/password        │
│                                                  [default: no-prompt-token]  │
│ --verify            --no-verify          <bool>  Verify credentials against  │
│                                                  the remote server before    │
│                                                  saving                      │
│                                                  [default: verify]           │
│ --use               --no-use             <bool>  Activate this context after │
│                                                  login                       │
│                                                  [default: use]              │
│ --help                                   <bool>  Show this message and exit. │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq auth logout`

```text
Usage: hq auth logout [OPTIONS]

 Clear stored credentials from a cluster context.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --cluster  -c      <str>   Context name to clear credentials from            │
│ --help             <bool>  Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq auth rotate-password`

```text
Usage: hq auth rotate-password [OPTIONS]

 Verify existing password and rotate to a confirmed new password.

 Args:
 username: Target RBAC principal username.
 dashboard_url: Optional dashboard HTTP endpoint override.
 offline: Skip HTTP and write directly to configured ADB/SQLite store.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --user     -u      <str>   Principal username to rotate [default: rjdw]      │
│ --url              <str>   Dashboard base URL (defaults to                   │
│                            HEXAQUEUE_DASHBOARD_URL)                          │
│ --offline          <bool>  Bypass HTTP and update Oracle ADB / SQLite        │
│                            directly                                          │
│ --help             <bool>  Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq auth whoami`

```text
Usage: hq auth whoami [OPTIONS]

 Show the active (or specified) cluster context, roles, and granted
 permissions.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --cluster      -c      <str>   Inspect a specific saved context              │
│ --permissions  -p      <bool>  Display effective roles and granted           │
│                                dot-notation permissions                      │
│ --role         -r      <str>   Preview effective permissions when viewing as │
│                                a specific role                               │
│ --json                 <bool>  Emit machine-readable JSON output             │
│ --help                 <bool>  Show this message and exit.                   │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq cancel`

```text
Usage: hq cancel [OPTIONS] {target_id}

 Cancel an active pipeline run or individual job, or a run group subtree.

 Args:
     target_id: Identifier of the run or job to cancel.
     group: Optional slash-separated group path prefix within a run.
     cascade: When cancelling a job, also cancel downstream DAG dependents.
     admin: Assert explicit administrative elevation.
     user: Requesting user identity.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Supports subtree group cancellation via ``--group`` and transitive DAG
     cancellation via ``--cascade`` alongside standard run-then-job lookup.
     Requires explicit ``--admin`` elevation for cross-user mutations.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    target_id      <str>  Run ID or Job ID to cancel [required]             │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --group                 -g      <str>   Optional slash-separated group path  │
│                                         prefix when cancelling a run subtree │
│ --cascade                       <bool>  Also cancel transitive downstream    │
│                                         DAG dependents when cancelling a job │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for cross-user             │
│                                         cancellation                         │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq cluster`

```text
Usage: hq cluster [OPTIONS] COMMAND [ARGS]...

 Manage and monitor remote cluster nodes, SSH tunnels, and CSP controllers

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ status    Inspect operational health and latency of the Hexaqueue cluster    │
│           controller.                                                        │
│ ping      Perform a rapid latency probe against the cluster controller.      │
│ tunnel    Establish, inspect, or terminate a secure SSH port-forwarding      │
│           tunnel to the remote cluster.                                      │
│ sync      Trigger remote repository synchronization and dependency           │
│           resolution over SSH.                                               │
│ discover  Discover available remote cluster nodes, active controllers, and   │
│           SSH connection endpoints.                                          │
│ journal   Stream systemd journal logs from a Hexaqueue service over SSH.     │
│ pool      Inspect cloud compute worker pool scaling status and instance      │
│           health.                                                            │
│ metrics   Display job and worker lifecycle flow metrics from                 │
│           `/v1/metrics/flow`.                                                │
│ logs      Query read-only infrastructure logs (worker journald & subnet flow │
│           logs).                                                             │
│ restart   Safely drain, restart all cluster services, and restore intake     │
│           (admin required).                                                  │
│ intake    Pause, resume, or inspect cluster job intake state                 │
│ notify    Inspect, configure, and test Apprise cluster notification routing  │
│ budget    Inspect or update burst-pool credit pacing budget strategy         │
│ service   Manage remote cluster systemd services over operator SSH           │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster SSH`

```text
Usage: hq cluster [OPTIONS] COMMAND [ARGS]...
Try 'hq cluster --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such command 'SSH'.                                                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster budget`

```text
Usage: hq cluster budget [OPTIONS] COMMAND [ARGS]...

 Inspect or update burst-pool credit pacing budget strategy

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ show  Inspect active cluster burst-pool budget strategy and remaining        │
│       credits.                                                               │
│ set   Update the active cluster burst-pool budget strategy (admin required). │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster discover`

```text
Usage: hq cluster discover [OPTIONS]

 Discover available remote cluster nodes, active controllers, and SSH
 connection endpoints.

 Args:
     provider: Provider discovery target filter.
     format_type: Output presentation format.

 Notes/Architectural Intent:
     Discovers remote nodes across environment variables, runner profiles, and
 SSH configuration,
     probing for live controller readiness to eliminate hardcoded endpoint
 references.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --provider  -p      <str>   Provider discovery target ('auto', 'oci', 'ssh', │
│                             'env', 'profiles')                               │
│                             [default: auto]                                  │
│ --format    -f      <str>   Output presentation format (table, json,         │
│                             markdown, rich, plain, auto).                    │
│                             [default: table]                                 │
│ --help              <bool>  Show this message and exit.                      │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster intake`

```text
Usage: hq cluster intake [OPTIONS] COMMAND [ARGS]...

 Pause, resume, or inspect cluster job intake state

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ status  Display current cluster job intake readiness and pause reason.       │
│ pause   Pause cluster job intake (GET /health/ready returns 503 for          │
│         local-runner fallback).                                              │
│ resume  Resume cluster job intake so remote runners accept new jobs.         │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster journal`

```text
Usage: hq cluster journal [OPTIONS]

 Stream systemd journal logs from a Hexaqueue service over SSH.

 Args:
     profile: Runner profile specifying target host and keys.
     host: Target remote cluster host IP or hostname.
     user: Administrative SSH user.
     key: Path to SSH private key identity file.
     unit: Service alias (controller, worker, dashboard) or systemd unit name.
     lines: Historical lines to fetch.
     follow: Whether to follow logs in real time.
     since: Optional journalctl ``--since`` filter.
     until: Optional journalctl ``--until`` filter.
     grep: Optional journalctl ``--grep`` pattern.
     no_tty: Force disabling pseudo-TTY allocation.

 Notes/Architectural Intent:
     Enables rapid debugging of host-level daemon failures, systemd restarts,
     and unhandled controller exceptions directly through the hq CLI.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --profile  -p                 <str>   Runner profile specifying target host  │
│                                       and keys                               │
│ --host     -h                 <str>   Target remote cluster host IP or       │
│                                       hostname                               │
│ --user     -u                 <str>   SSH login user (administrative,        │
│                                       default: ubuntu)                       │
│ --key      -i                 <str>   Path to SSH private key identity file  │
│ --unit                        <str>   Target service alias                   │
│                                       (controller|worker|dashboard) or       │
│                                       systemd unit                           │
│                                       [default: controller]                  │
│ --lines    -n                 <int>   Number of journal log lines to display │
│                                       [default: 50]                          │
│            -f  --no-follow    <bool>  Continuously follow journal stream     │
│                                       [default: f]                           │
│ --since                       <str>   Show entries since timestamp (e.g. '1  │
│                                       hour ago')                             │
│ --until                       <str>   Show entries until timestamp           │
│ --grep                        <str>   Filter journal entries matching        │
│                                       pattern                                │
│ --no-tty                      <bool>  Disable pseudo-TTY allocation          │
│                                       (auto-enabled when non-TTY)            │
│ --help                        <bool>  Show this message and exit.            │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster logs`

```text
Usage: hq cluster logs [OPTIONS]

 Query read-only infrastructure logs (worker journald & subnet flow logs).

 Notes/Architectural Intent:
 Delegates to GET /v1/cluster/infra-logs on the controller so operators
 can inspect post-termination worker logs without direct cloud read IAM.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --url             <str>                     Hexaqueue controller base URL    │
│                                             [env var: HEXAQUEUE_SERVER_URL]  │
│                                             [default: http://127.0.0.1:8000] │
│ --token           <str>                     Bearer auth token                │
│                                             [env var: HEXAQUEUE_ADMIN_TOKEN] │
│ --node            <str>                     Filter by worker node ID or      │
│                                             hostname                         │
│ --source          <str>                     Log source filter: all,          │
│                                             worker_journal, or flow_log      │
│                                             [default: all]                   │
│ --ip              <str>                     Filter by source/destination IP  │
│                                             address                          │
│ --text            <str>                     Plain-text substring filter      │
│ --since           <str>                     Start time (relative like 15m,   │
│                                             1h, 2d or ISO 8601 UTC           │
│                                             timestamp)                       │
│ --limit           <int range> [1<=x<=1000]  Maximum number of log entries to │
│                                             return                           │
│                                             [default: 100]                   │
│ --format  -f      <str>                     Output presentation format       │
│                                             (table, json, markdown, rich,    │
│                                             plain, auto).                    │
│                                             [default: table]                 │
│ --help            <bool>                    Show this message and exit.      │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster metrics`

```text
Usage: hq cluster metrics [OPTIONS]

 Display job and worker lifecycle flow metrics from `/v1/metrics/flow`.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --window       -w      <str>   Aggregation window: 1h, 24h, 7d, or 30d       │
│                                [default: 24h]                                │
│ --url                  <str>   Hexaqueue controller base URL                 │
│                                [env var: HEXAQUEUE_SERVER_URL]               │
│                                [default: http://127.0.0.1:8000]              │
│ --profile      -p      <str>   Cluster profile from                          │
│                                ~/.config/hexaqueue/clusters.toml             │
│ --token                <str>   Optional bearer token                         │
│                                [env var: HEXAQUEUE_API_TOKEN]                │
│ --admin-token          <str>   Optional administrative elevation token for   │
│                                cluster-wide worker stats                     │
│                                [env var: HEXAQUEUE_ADMIN_TOKEN]              │
│ --json                 <bool>  Emit raw JSON payload                         │
│ --help                 <bool>  Show this message and exit.                   │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster notify`

```text
Usage: hq cluster notify [OPTIONS] COMMAND [ARGS]...

 Inspect, configure, and test Apprise cluster notification routing

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ status      Display active Apprise notification routing settings (secrets    │
│             masked).                                                         │
│ set         Update and persist category-routed Apprise notification          │
│             settings.                                                        │
│ test        Send a synthetic test alert to configured Apprise channels.      │
│ prefs-show  Display personal notification filter preferences (secrets        │
│             masked).                                                         │
│ prefs-set   Update and persist personal notification filter preferences.     │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster ping`

```text
Usage: hq cluster ping [OPTIONS]

 Perform a rapid latency probe against the cluster controller.

 Args:
     profile: Profile name to target.
     url: Explicit Hexaqueue controller URL override.

 Raises:
     typer.Exit: With code 1 if ping probe fails.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --profile  -p      <str>   Profile name to target                            │
│ --url      -u      <str>   Explicit Hexaqueue controller URL override        │
│ --help             <bool>  Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster pool`

```text
Usage: hq cluster pool [OPTIONS]

 Inspect cloud compute worker pool scaling status and instance health.

 Args:
     profile: Runner profile specifying target host and keys.
     host: Target remote cluster host IP or hostname.
     user: Administrative SSH user.
     pool_id: Explicit cloud instance pool identifier override.
     local: Whether to execute pool inspection locally.
     format_type: Chosen serialization output format.

 Notes/Architectural Intent:
     Exposes low-level CSP instance pool elasticity, pending instance boots,
     and private IP topology directly through the unified hq CLI.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --profile  -p      <str>   Runner profile specifying target host and keys    │
│ --host     -h      <str>   Target remote cluster host IP or hostname         │
│ --user     -u      <str>   SSH login user (administrative, default: ubuntu)  │
│ --pool-id          <str>   Explicit OCI instance pool OCID override          │
│ --local            <bool>  Query local OCI SDK instead of delegating to      │
│                            remote host via SSH                               │
│ --format   -f      <str>   Output presentation format (table, json,          │
│                            markdown, rich, plain, auto).                     │
│                            [default: table]                                  │
│ --help             <bool>  Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster resolution`

```text
Usage: hq cluster [OPTIONS] COMMAND [ARGS]...
Try 'hq cluster --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such command 'resolution'.                                                │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster restart`

```text
Usage: hq cluster restart [OPTIONS]

 Safely drain, restart all cluster services, and restore intake (admin
 required).

 Args:
     admin: Required safety flag asserting administrative elevation.
     now: Skip graceful drain and restart immediately.
     confirm: Non-interactive confirmation required when ``--now`` is set.
     timeout: Maximum seconds to wait for ``RUNNING`` jobs to drain.
     poll_interval: Polling interval in seconds during drain.
     reason: Reason recorded on the intake pause and timeline maintenance
 marker.
     profile: Optional runner/cluster profile name.
     host: Optional remote host override.
     user: Optional administrative SSH user override.
     key: Optional SSH private key path override.
     url: Optional controller URL override.
     token: Optional bearer auth token.

 Raises:
     typer.Exit: With code 1 on failed safety checks, drain timeout, SSH error,
         or readiness recovery failure.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --admin                  <bool>   Explicitly assert administrative elevation │
│                                   (required)                                 │
│ --now                    <bool>   Restart immediately without waiting for    │
│                                   RUNNING jobs to drain                      │
│ --confirm                <bool>   Skip interactive confirmation prompt       │
│                                   required for --now mode                    │
│ --timeout                <float>  Maximum seconds to wait for RUNNING jobs   │
│                                   to drain in default mode                   │
│                                   [default: 300.0]                           │
│ --poll-interval          <float>  Seconds between drain polling checks       │
│                                   [default: 5.0]                             │
│ --reason                 <str>    Audit/maintenance window reason recorded   │
│                                   for timeline markers                       │
│                                   [default: operator cluster restart]        │
│ --profile        -p      <str>    Cluster profile                            │
│ --host                   <str>    Remote cluster host IP                     │
│ --user                   <str>    Administrative SSH user                    │
│ --key                    <str>    Operator SSH private key path              │
│ --url                    <str>    Controller URL                             │
│ --token                  <str>    Bearer auth token                          │
│                                   [env var: HEXAQUEUE_CI_TOKEN]              │
│ --help                   <bool>   Show this message and exit.                │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster service`

```text
Usage: hq cluster service [OPTIONS] COMMAND [ARGS]...

 Manage remote cluster systemd services over operator SSH

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ restart  Restart a managed systemd service on the cluster host via operator  │
│          SSH.                                                                │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster status`

```text
Usage: hq cluster status [OPTIONS]

 Inspect operational health and latency of the Hexaqueue cluster controller.

 Args:
     profile: Active runner profile name to inspect.
     url: Explicit Hexaqueue controller URL override.
     format_type: Chosen serialization output format.

 Raises:
     typer.Exit: With code 1 if controller is unreachable.

 Notes/Architectural Intent:
     Probes the cluster controller `/health` endpoint and inspects active CSP
 provider
     guards to give operators immediate visibility into cluster readiness.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --profile  -p      <str>   Active runner profile name to inspect             │
│ --url      -u      <str>   Explicit Hexaqueue controller URL override        │
│ --format   -f      <str>   Output presentation format (table, json,          │
│                            markdown, rich, plain, auto).                     │
│                            [default: table]                                  │
│ --help             <bool>  Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster sync`

```text
Usage: hq cluster sync [OPTIONS]

 Trigger remote repository synchronization and dependency resolution over SSH.

 Args:
     profile: Runner profile specifying target host and keys.
     host: Target remote cluster host IP or hostname.
     user: SSH login user.
     key: Path to SSH private key identity file.
     ssh_port: Remote SSH server port.
     repo_dir: Remote workspace repository directory.
     branch: Git branch to fetch and reset to.

 Raises:
     typer.Exit: With code 1 if synchronization fails.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --profile   -p      <str>   Runner profile specifying target host and keys   │
│ --host      -h      <str>   Target remote cluster host IP or hostname        │
│ --user      -u      <str>   SSH login user [default: hexaqueue-ci]           │
│ --key       -i      <str>   Path to SSH private key identity file            │
│ --ssh-port          <int>   Remote SSH server port [default: 22]             │
│ --repo-dir          <str>   Remote workspace repository directory            │
│                             [default: ~/hexaqueue]                           │
│ --branch    -b      <str>   Git branch to fetch and reset to [default: main] │
│ --help              <bool>  Show this message and exit.                      │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq cluster tunnel`

```text
Usage: hq cluster tunnel [OPTIONS]

 Establish, inspect, or terminate a secure SSH port-forwarding tunnel to the
 remote cluster.

 Args:
     profile: Runner profile specifying target host and keys.
     host: Target remote cluster host IP or hostname.
     port: Local forwarding listen port.
     remote_port: Remote daemon port.
     user: SSH login user.
     key: Path to SSH private key identity file.
     ssh_port: Remote SSH server port.
     stop: Terminate active SSH tunnel on local port.
     status_only: Report active/inactive tunnel status without mutating state.
     restart: Stop any existing tunnel and establish a fresh one.
     keepalive: Probe tunnel health and restart automatically if unreachable.

 Raises:
     typer.Exit: With code 1 if tunnel establishment or teardown fails.

 Notes/Architectural Intent:
     Enforces zero-trust isolation: rather than exposing port 8000 to the
 public internet,
     this command establishes an encrypted ControlMaster SSH tunnel directly to
 the controller.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --profile      -p      <str>   Runner profile specifying target host and     │
│                                keys                                          │
│ --host         -h      <str>   Target remote cluster host IP or hostname     │
│ --port                 <int>   Local forwarding listen port [default: 8000]  │
│ --remote-port          <int>   Remote daemon port [default: 8000]            │
│ --user         -u      <str>   SSH login user [default: hexaqueue-ci]        │
│ --key          -i      <str>   Path to SSH private key identity file         │
│ --ssh-port             <int>   Remote SSH server port [default: 22]          │
│ --stop                 <bool>  Terminate active SSH tunnel on local port     │
│ --status               <bool>  Inspect whether the cluster SSH tunnel is     │
│                                active                                        │
│ --restart              <bool>  Restart the active SSH tunnel on local port   │
│ --keepalive            <bool>  Probe tunnel health and restart if stale      │
│ --help                 <bool>  Show this message and exit.                   │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq collateral`

```text
Usage: hq collateral [OPTIONS] COMMAND [ARGS]...

 Manage, stage, and inspect collateral artifacts and binaries

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ push          Stage and register a collateral artifact for compute           │
│               execution.                                                     │
│ stage         Stage and register a collateral artifact for compute           │
│               execution.                                                     │
│ list          List collateral bundles visible to the requesting identity.    │
│ inspect       Inspect detailed metadata and URIs for a single collateral     │
│               bundle.                                                        │
│ promote       Promote a TEMPORARY collateral bundle to PERMANENT retention   │
│               tier.                                                          │
│ pin           Pin a collateral bundle to prevent eviction during active      │
│               usage.                                                         │
│ unpin         Unpin a collateral bundle to allow garbage collection          │
│               reclamation.                                                   │
│ delete        Delete an unused collateral bundle from CAS storage.           │
│ evict         Trigger garbage collection eviction for expired temporary      │
│               collateral.                                                    │
│ purge-unused  Purge all unused TEMPORARY collateral bundles immediately      │
│               without waiting for TTL.                                       │
│ gc-config     Read or update (admin-only) persistent CAS collateral GC       │
│               configuration.                                                 │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral delete`

```text
Usage: hq collateral delete [OPTIONS] {collateral_id}

 Delete an unused collateral bundle from CAS storage.

 Args:
 collateral_id: Target collateral bundle identifier.
 user: Requesting user identity.
 admin: Administrative elevation flag.
 url: Optional remote controller base URL.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    collateral_id      <str>  Collateral bundle ID to delete [required]     │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral evict`

```text
Usage: hq collateral evict [OPTIONS]

 Trigger garbage collection eviction for expired temporary collateral.

 Args:
 max_age_seconds: Optional maximum age threshold in seconds.
 high_watermark_bytes: Optional storage ceiling in bytes.
 user: Requesting user identity.
 admin: Administrative elevation flag.
 format_type: Output presentation format.
 url: Optional remote controller base URL.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --max-age                       <int range> [x>=1]  Maximum TTL age in       │
│                                                     seconds before evicting  │
│                                                     unused temporary bundles │
│ --high-watermark                <int range> [x>=1]  Storage high watermark   │
│                                                     ceiling in bytes to      │
│                                                     enforce during eviction  │
│ --user                  -u      <str>               Requesting user identity │
│                                                     [default: default]       │
│ --admin                         <bool>              Assert explicit          │
│                                                     administrative elevation │
│ --format                -f      <str>               Output presentation      │
│                                                     format (table, json,     │
│                                                     markdown, rich, plain,   │
│                                                     auto).                   │
│                                                     [default: table]         │
│ --url,--controller-url          <str>               Remote Hexaqueue         │
│                                                     controller URL (or set   │
│                                                     HEXAQUEUE_CONTROLLER_URL │
│                                                     / HEXAQUEUE_URL).        │
│ --help                          <bool>              Show this message and    │
│                                                     exit.                    │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral gc-config`

```text
Usage: hq collateral gc-config [OPTIONS]

 Read or update (admin-only) persistent CAS collateral GC configuration.

 Args:
 enabled: Optional toggle to enable or disable background GC sweeps.
 interval_seconds: Optional sweep interval override in seconds.
 max_age_seconds: Optional default temporary bundle TTL override in seconds.
 clear_max_age: Clear default TTL to ``None``.
 high_watermark_bytes: Optional temporary storage ceiling override in bytes.
 clear_high_watermark: Clear storage ceiling to ``None``.
 user: Requesting user identity.
 admin: Explicit administrative elevation flag (required for mutations).
 format_type: Output presentation format.
 url: Optional remote controller base URL.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --enabled               --disabled    <bool>             Enable or disable   │
│                                                          background          │
│                                                          CollateralGcRunner  │
│ --interval                            <float range>      Background GC sweep │
│                                       [x>=0.001]         interval in seconds │
│ --max-age                             <int range>        Default TTL in      │
│                                       [x>=1]             seconds for         │
│                                                          TEMPORARY           │
│                                                          collateral bundles  │
│ --clear-max-age                       <bool>             Clear default       │
│                                                          max-age TTL         │
│                                                          (disable age-based  │
│                                                          eviction)           │
│ --high-watermark                      <int range>        Temporary           │
│                                       [x>=1]             collateral storage  │
│                                                          high-watermark      │
│                                                          ceiling in bytes    │
│ --clear-high-wate…                    <bool>             Clear temporary     │
│                                                          collateral storage  │
│                                                          high-watermark      │
│                                                          ceiling             │
│ --user              -u                <str>              Requesting user     │
│                                                          identity            │
│                                                          [default: default]  │
│ --admin                               <bool>             Assert explicit     │
│                                                          administrative      │
│                                                          elevation (required │
│                                                          for writes)         │
│ --format            -f                <str>              Output presentation │
│                                                          format (table,      │
│                                                          json, markdown,     │
│                                                          rich, plain, auto). │
│                                                          [default: table]    │
│ --url,--controlle…                    <str>              Remote Hexaqueue    │
│                                                          controller URL (or  │
│                                                          set                 │
│                                                          HEXAQUEUE_CONTROLL… │
│                                                          / HEXAQUEUE_URL).   │
│ --help                                <bool>             Show this message   │
│                                                          and exit.           │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral inspect`

```text
Usage: hq collateral inspect [OPTIONS] {collateral_id}

 Inspect detailed metadata and URIs for a single collateral bundle.

 Args:
 collateral_id: Target collateral bundle identifier.
 user: Requesting user identity.
 admin: Administrative elevation flag.
 format_type: Output presentation format.
 url: Optional remote controller base URL.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    collateral_id      <str>  Collateral bundle ID to inspect [required]    │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral list`

```text
Usage: hq collateral list [OPTIONS]

 List collateral bundles visible to the requesting identity.

 Args:
     user: Requesting user identity.
     admin: Administrative elevation flag.
     format_type: Output presentation format.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Non-admin callers see only bundles owned by ``user``; elevated callers
     inspect all cluster collateral bundles.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation to view all owners'        │
│                                         collateral                           │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral pin`

```text
Usage: hq collateral pin [OPTIONS] {collateral_id}

 Pin a collateral bundle to prevent eviction during active usage.

 Args:
 collateral_id: Target collateral bundle identifier.
 user: Requesting user identity.
 admin: Administrative elevation flag.
 format_type: Output presentation format.
 url: Optional remote controller base URL.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    collateral_id      <str>  Collateral bundle ID to pin [required]        │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral promote`

```text
Usage: hq collateral promote [OPTIONS] {collateral_id}

 Promote a TEMPORARY collateral bundle to PERMANENT retention tier.

 Args:
 collateral_id: Target collateral bundle identifier.
 user: Requesting user identity.
 admin: Administrative elevation flag (required).
 format_type: Output presentation format.
 url: Optional remote controller base URL.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    collateral_id      <str>  Collateral bundle ID to promote [required]    │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation (required for PERMANENT    │
│                                         promotion)                           │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral purge-unused`

```text
Usage: hq collateral purge-unused [OPTIONS]

 Purge all unused TEMPORARY collateral bundles immediately without waiting for
 TTL.

 Args:
 dry_run: Preview eligible bundles and reclaimable bytes without deleting.
 all_owners: Purge across all owners (requires ``--admin``).
 target_user: Target owner whose unused temporary bundles to purge.
 user: Requesting user identity.
 admin: Explicit administrative elevation flag.
 format_type: Output presentation format.
 url: Optional remote controller base URL.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --dry-run                       <bool>  Preview eligible unused temporary    │
│                                         bundles without deleting             │
│ --all                           <bool>  Purge unused temporary bundles       │
│                                         across all owners (admin only)       │
│ --target-user,--owner           <str>   Purge unused temporary bundles for a │
│                                         specific user (admin only if not     │
│                                         self)                                │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral push`

```text
Usage: hq collateral push [OPTIONS] {file_path}

 Stage and register a collateral artifact for compute execution.

 Args:
     file_path: Local file path to stage.
     name: Logical name override.
     tier: Retention tier string.
     kind: Collateral classification kind.
     ttl_seconds: Optional custom TTL in seconds for TEMPORARY collateral.
     user: Submitting user identity.
     admin: Administrative elevation flag.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Calculates cryptographic SHA-256 digest and stages metadata and payload
     through ``ClientPort`` (CQRS locally, or ``/v1/collateral/stage``
 remotely).

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    file_path      <path>  Path to local collateral file or bundle to stage │
│                             [required]                                       │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --name                  -n      <str>               Override logical         │
│                                                     collateral name          │
│                                                     (defaults to filename)   │
│ --tier                          <str>               Collateral retention     │
│                                                     tier (TEMPORARY,         │
│                                                     PERMANENT)               │
│                                                     [default: TEMPORARY]     │
│ --kind                          <str>               Collateral kind (BUNDLE, │
│                                                     OS_IMAGE,                │
│                                                     CONTAINER_IMAGE,         │
│                                                     TEST_BINARY, DATASET)    │
│                                                     [default: BUNDLE]        │
│ --ttl                           <int range> [x>=1]  Optional custom TTL in   │
│                                                     seconds for TEMPORARY    │
│                                                     collateral               │
│ --user                  -u      <str>               Submitting user identity │
│                                                     [default: default]       │
│ --admin                         <bool>              Assert explicit          │
│                                                     administrative elevation │
│ --url,--controller-url          <str>               Remote Hexaqueue         │
│                                                     controller URL (or set   │
│                                                     HEXAQUEUE_CONTROLLER_URL │
│                                                     / HEXAQUEUE_URL).        │
│ --help                          <bool>              Show this message and    │
│                                                     exit.                    │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral stage`

```text
Usage: hq collateral stage [OPTIONS] {file_path}

 Stage and register a collateral artifact for compute execution.

 Args:
     file_path: Local file path to stage.
     name: Logical name override.
     tier: Retention tier string.
     kind: Collateral classification kind.
     ttl_seconds: Optional custom TTL in seconds for TEMPORARY collateral.
     user: Submitting user identity.
     admin: Administrative elevation flag.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Calculates cryptographic SHA-256 digest and stages metadata and payload
     through ``ClientPort`` (CQRS locally, or ``/v1/collateral/stage``
 remotely).

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    file_path      <path>  Path to local collateral file or bundle to stage │
│                             [required]                                       │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --name                  -n      <str>               Override logical         │
│                                                     collateral name          │
│                                                     (defaults to filename)   │
│ --tier                          <str>               Collateral retention     │
│                                                     tier (TEMPORARY,         │
│                                                     PERMANENT)               │
│                                                     [default: TEMPORARY]     │
│ --kind                          <str>               Collateral kind (BUNDLE, │
│                                                     OS_IMAGE,                │
│                                                     CONTAINER_IMAGE,         │
│                                                     TEST_BINARY, DATASET)    │
│                                                     [default: BUNDLE]        │
│ --ttl                           <int range> [x>=1]  Optional custom TTL in   │
│                                                     seconds for TEMPORARY    │
│                                                     collateral               │
│ --user                  -u      <str>               Submitting user identity │
│                                                     [default: default]       │
│ --admin                         <bool>              Assert explicit          │
│                                                     administrative elevation │
│ --url,--controller-url          <str>               Remote Hexaqueue         │
│                                                     controller URL (or set   │
│                                                     HEXAQUEUE_CONTROLLER_URL │
│                                                     / HEXAQUEUE_URL).        │
│ --help                          <bool>              Show this message and    │
│                                                     exit.                    │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral unpin`

```text
Usage: hq collateral unpin [OPTIONS] {collateral_id}

 Unpin a collateral bundle to allow garbage collection reclamation.

 Args:
 collateral_id: Target collateral bundle identifier.
 user: Requesting user identity.
 admin: Administrative elevation flag.
 format_type: Output presentation format.
 url: Optional remote controller base URL.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    collateral_id      <str>  Collateral bundle ID to unpin [required]      │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq collateral without`

```text
Usage: hq collateral [OPTIONS] COMMAND [ARGS]...
Try 'hq collateral --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such command 'without'.                                                   │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq context`

```text
Usage: hq context [OPTIONS] COMMAND [ARGS]...

 Manage named remote Hexaqueue cluster contexts

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ list     List saved cluster contexts and highlight the active selection.     │
│ use      Select the active cluster context (or 'local' for in-process mode). │
│ add      Add or update a named cluster context.                              │
│ remove   Delete a saved cluster context.                                     │
│ current  Display the currently active cluster context.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq context add`

```text
Usage: hq context add [OPTIONS] {name}

 Add or update a named cluster context.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Unique context name (e.g. 'oci-prod') [required]       │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ *  --url                            <str>   Remote controller base URL (e.g. │
│                                             Tailscale Serve HTTPS URL)       │
│                                             [required]                       │
│    --user           -u              <str>   Default Hexaqueue principal ID   │
│                                             for this context                 │
│                                             [default: default]               │
│    --dashboard-url                  <str>   Optional companion dashboard URL │
│    --use                --no-use    <bool>  Activate this context            │
│                                             immediately                      │
│                                             [default: use]                   │
│    --help                           <bool>  Show this message and exit.      │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq context current`

```text
Usage: hq context current [OPTIONS]

 Display the currently active cluster context.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq context list`

```text
Usage: hq context list [OPTIONS]

 List saved cluster contexts and highlight the active selection.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq context remove`

```text
Usage: hq context remove [OPTIONS] {name}

 Delete a saved cluster context.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Context name to remove [required]                      │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq context use`

```text
Usage: hq context use [OPTIONS] {name}

 Select the active cluster context (or 'local' for in-process mode).

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    name      <str>  Context name to activate, or 'local' to clear the      │
│                       active remote context                                  │
│                       [required]                                             │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq dashboard`

```text
Usage: hq dashboard [OPTIONS] COMMAND [ARGS]...

 Manage the Hexaqueue dashboard SSH tunnel and open the UI

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ open    Ensure the SSH tunnel is up (if required) and open the dashboard in  │
│         a browser.                                                           │
│ tunnel  Start, inspect, or stop the dashboard SSH tunnel                     │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq dashboard a`

```text
Usage: hq dashboard [OPTIONS] COMMAND [ARGS]...
Try 'hq dashboard --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such command 'a'.                                                         │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq dashboard open`

```text
Usage: hq dashboard open [OPTIONS]

 Ensure the SSH tunnel is up (if required) and open the dashboard in a browser.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --host                 <str>   Remote OCI host                               │
│ --user         -u      <str>   Remote SSH user                               │
│ --local-port           <int>   Local loopback port [default: 8080]           │
│ --remote-port          <int>   Remote dashboard port [default: 8080]         │
│ --no-tunnel            <bool>  Skip starting SSH tunnel                      │
│ --help                 <bool>  Show this message and exit.                   │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq dashboard tunnel`

```text
Usage: hq dashboard tunnel [OPTIONS] COMMAND [ARGS]...

 Start, inspect, or stop the dashboard SSH tunnel

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ start   Start the SSH port-forward tunnel to the OCI dashboard if not        │
│         running.                                                             │
│ status  Report whether the dashboard SSH tunnel is currently active.         │
│ stop    Destroy the active dashboard SSH tunnel.                             │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq decay`

```text
Usage: hq [OPTIONS] COMMAND [ARGS]...
Try 'hq --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such command 'decay'.                                                     │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq exec`

```text
Usage: hq exec [OPTIONS] {job_id} {command}...

 Spawn an interactive PTY session inside a running job environment.

 Args:
     job_id: Target running job identifier.
     command: Command vector to execute in terminal PTY.
     user: Requesting user identity for RBAC validation.
     admin: Whether explicit administrative elevation is requested.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Connects local terminal to remote worker PTY master bridge with RBAC
 authorization.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    job_id          <str>        Job ID to execute command in [required]    │
│ *    command...      <list[str]>  Command vector to run inside job           │
│                                   environment                                │
│                                   [required]                                 │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --user                  -u      <str>   Requesting username                  │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq explain`

```text
Usage: hq explain [OPTIONS] {job_id}

 Display rich priority math and resource blocker breakdown for a job.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Job ID to explain [required]                         │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --user                  -u      <str>   Requesting username                  │
│                                         [default: default]                   │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq fairshare`

```text
Usage: hq fairshare [OPTIONS]

 Inspect hierarchical fair-share tree, historical usage, and decay factors.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --user                  -u      <str>   Requesting username                  │
│                                         [default: default]                   │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq hold`

```text
Usage: hq hold [OPTIONS] {job_id}

 Place an administrative hold on a pending job.

 Args:
     job_id: Identifier of the pending job to hold.
     admin: Assert explicit administrative elevation.
     user: Requesting user identity.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Transitions job state to BLOCKED and removes it from the scheduling
 candidate pool.
     Requires explicit --admin elevation for cross-user mutations.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Job ID to place on administrative hold [required]    │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for cross-user hold        │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq jobs`

```text
Usage: hq jobs [OPTIONS]

 List registered jobs across runs or within a specific run.

 Args:
 run_id: Optional run identifier filter.
 user: Requesting user identity.
 admin: Explicit administrative elevation flag.
 format_type: Output presentation format.
 url: Optional remote controller base URL.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --run-id                -r      <str>   Optional run identifier filter       │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation to list all tenants' jobs  │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq list`

```text
Usage: hq list [OPTIONS]

 List registered jobs across runs or within a specific run.

 Args:
 run_id: Optional run identifier filter.
 user: Requesting user identity.
 admin: Explicit administrative elevation flag.
 format_type: Output presentation format.
 url: Optional remote controller base URL.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --run-id                -r      <str>   Optional run identifier filter       │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation to list all tenants' jobs  │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq logs`

```text
Usage: hq logs [OPTIONS] {job_id}

 View stdout and stderr logs for a job.

 Args:
     job_id: Target job identifier.
     follow: Stream chunks asynchronously in real time.
     tail: Number of historical lines to tail.
     url_only: Print preauthenticated direct storage download URL.
     user: Requesting user identity.
     admin: Explicit administrative elevation flag.
     controller_url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Demuxes real-time stdout, stderr, and system log chunks with ANSI
 fidelity.
     Supports control-plane deference via direct presigned object storage
 download URLs.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Job ID to fetch logs for [required]                  │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --follow          -f      <bool>  Follow stream output in real time          │
│ --tail            -n      <int>   Number of lines to show from end           │
│ --url                     <bool>  Print presigned direct download URL        │
│                                   instead of fetching                        │
│ --user            -u      <str>   Requesting user identity                   │
│                                   [default: default]                         │
│ --admin                   <bool>  Assert explicit administrative elevation   │
│ --controller-url          <str>   Remote Hexaqueue controller URL (or set    │
│                                   HEXAQUEUE_CONTROLLER_URL / HEXAQUEUE_URL). │
│ --help                    <bool>  Show this message and exit.                │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq mcp`

```text
Usage: hq mcp [OPTIONS] COMMAND [ARGS]...

 Manage and run Hexaqueue Model Context Protocol (MCP) server

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ run  Run Hexaqueue MCP driving adapter over stdio transport.                 │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq mcp run`

```text
Usage: hq mcp run [OPTIONS]

 Run Hexaqueue MCP driving adapter over stdio transport.

 Notes/Architectural Intent:
     Standard entrypoint for AI coding assistants configured with local
     subprocesses ('hq mcp run'). Supports read-only sandboxing and granular
     tool filters via command options or TOML configuration.

 Args:
     name: Name of the MCP server instance.
     config_file: Optional path to TOML configuration file.
     read_only: Restrict MCP tools to read-only queries.
     tools: Comma-separated list of enabled tools.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --name       -n      <str>   MCP server name [default: hexaqueue-mcp]        │
│ --config     -c      <str>   Path to TOML configuration file                 │
│ --read-only          <bool>  Restrict MCP tools to read-only queries         │
│                              (disables mutations)                            │
│ --tools              <str>   Comma-separated list of enabled tools (e.g.     │
│                              'list_jobs,get_run_status')                     │
│ --help               <bool>  Show this message and exit.                     │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq node`

```text
Usage: hq node [OPTIONS] COMMAND [ARGS]...

 Inspect worker nodes and establish administrative bastion sessions

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ list           List registered compute worker nodes and their telemetry      │
│                pulses.                                                       │
│ ssh            Open an administrative bastion terminal session on a worker   │
│                node.                                                         │
│ join           Attach this workstation as a pull-based worker node to a      │
│                Hexaqueue cluster.                                            │
│ leave          Signal a running workstation pull-worker to drain and exit    │
│                cleanly.                                                      │
│ control-state  Inspect cordon, drain, and quarantine flags for a worker      │
│                node.                                                         │
│ cordon         Stop scheduling new job leases on a node without killing jobs │
│ uncordon       Clear cordon/drain flags so scheduling resumes on a node      │
│ drain          Stop new leases while allowing in-flight jobs to finish       │
│ quarantine     Quarantine a node pending operator remediation                │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq node Hexaqueue`

```text
Usage: hq node [OPTIONS] COMMAND [ARGS]...
Try 'hq node --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such command 'Hexaqueue'.                                                 │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq node control-state`

```text
Usage: hq node control-state [OPTIONS] {node_id}

 Inspect cordon, drain, and quarantine flags for a worker node.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    node_id      <str>  Target worker node ID [required]                    │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --context               -c      <str>   Named cluster context                │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq node cordon`

```text
Usage: hq node cordon [OPTIONS] {node_id}

 Stop scheduling new job leases on a node without killing jobs

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    node_id      <str>  Target worker node ID [required]                    │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for node intervention      │
│ --context               -c      <str>   Named cluster context                │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq node drain`

```text
Usage: hq node drain [OPTIONS] {node_id}

 Stop new leases while allowing in-flight jobs to finish

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    node_id      <str>  Target worker node ID [required]                    │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for node intervention      │
│ --context               -c      <str>   Named cluster context                │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq node join`

```text
Usage: hq node join [OPTIONS]

 Attach this workstation as a pull-based worker node to a Hexaqueue cluster.

 Notes/Architectural Intent:
 Uses outbound HTTP polling against SliceLeaseCoordinator so workstations
 behind NAT or Tailscale can execute slices without opening inbound ports.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --context               -c      <str>                  Named cluster context │
│                                                        from contexts.toml    │
│ --url,--controller-url          <str>                  Remote Hexaqueue      │
│                                                        controller URL (or    │
│                                                        set                   │
│                                                        HEXAQUEUE_CONTROLLER… │
│                                                        / HEXAQUEUE_URL).     │
│ --token                         <str>                  Bearer or             │
│                                                        worker-scoped token   │
│                                                        override              │
│                                                        [env var:             │
│                                                        HEXAQUEUE_TOKEN]      │
│ --pool                          <str>                  Worker pool label     │
│                                                        (requires --admin;    │
│                                                        non-admin nodes       │
│                                                        always use            │
│                                                        'personal')           │
│ --max-jobs,--concurre…          <int range>            Maximum concurrent    │
│                                 [1<=x<=16]             leased jobs/slices on │
│                                                        this workstation      │
│                                                        [default: 1]          │
│ --ocpus,--max-cpus              <int range> [x>=1]     Maximum CPU cores     │
│                                                        advertised and        │
│                                                        exposed to task       │
│                                                        subprocesses (clamped │
│                                                        to host CPU count)    │
│ --container                     <bool>                 Advertise container   │
│                                                        isolation capability  │
│                                                        on this workstation   │
│ --max-cpu-pct                   <float range>          Pause lease polling   │
│                                 [1.0<=x<=100.0]        when local CPU        │
│                                                        utilization exceeds   │
│                                                        this percentage       │
│ --max-memory-mb                 <int range> [x>=256]   Pause lease polling   │
│                                                        when local used       │
│                                                        memory exceeds this   │
│                                                        MB threshold          │
│ --idle-only                     <bool>                 Pause lease polling   │
│                                                        when local            │
│                                                        workstation CPU       │
│                                                        utilization exceeds   │
│                                                        50%                   │
│ --ac-only                       <bool>                 Pause lease polling   │
│                                                        when running on       │
│                                                        battery power         │
│ --min-battery-pct               <float range>          Pause lease polling   │
│                                 [1.0<=x<=100.0]        when discharging      │
│                                                        below this battery    │
│                                                        percentage            │
│ --admin                         <bool>                 Request admin-scoped  │
│                                                        TEAM or SHARED node   │
│                                                        registration          │
│                                                        (validated            │
│                                                        server-side)          │
│ --tier                          <str>                  Node trust tier       │
│                                                        (PERSONAL, TEAM,      │
│                                                        SHARED). Non-admin    │
│                                                        callers are always    │
│                                                        PERSONAL.             │
│ --team-id                       <str>                  Optional team ID to   │
│                                                        bind a TEAM-tier      │
│                                                        worker node           │
│ --idle-timeout                  <float range>          Seconds of inactivity │
│                                 [x>=0.0]               before exiting (0     │
│                                                        stays attached until  │
│                                                        stopped)              │
│                                                        [default: 0.0]        │
│ --worker-id                     <str>                  Optional explicit     │
│                                                        worker ID             │
│ --help                          <bool>                 Show this message and │
│                                                        exit.                 │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq node leave`

```text
Usage: hq node leave [OPTIONS]

 Signal a running workstation pull-worker to drain and exit cleanly.

 Notes/Architectural Intent:
 Sends SIGTERM to the local workstation worker PID recorded by
 ``hq node join`` so active leases drain before process exit.
 ``PERSONAL`` nodes may be left freely by their owner; ``TEAM``,
 ``SHARED``, and legacy nodes without a ``.tier`` sidecar require
 ``--admin`` (fail closed).

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --admin        <bool>  Required to drain and leave TEAM or SHARED            │
│                        workstation workers                                   │
│ --help         <bool>  Show this message and exit.                           │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq node list`

```text
Usage: hq node list [OPTIONS]

 List registered compute worker nodes and their telemetry pulses.

 Args:
 format_type: Chosen serialization output format.
 user: Requesting user identity.
 admin: Explicit administrative elevation flag.
 context: Optional named cluster context override.
 all_clusters: Merge local workers alongside all saved remote contexts.
 url: Optional remote controller base URL.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --format                    -f      <str>   Output presentation format       │
│                                             (table, json, markdown, rich,    │
│                                             plain, auto).                    │
│                                             [default: table]                 │
│ --user                      -u      <str>   Requesting user identity         │
│                                             [default: default]               │
│ --admin                             <bool>  Assert explicit administrative   │
│                                             elevation                        │
│ --context                   -c      <str>   Named cluster context to query   │
│ --all-clusters,--federated          <bool>  Federate local workers with all  │
│                                             configured remote cluster        │
│                                             contexts                         │
│ --url,--controller-url              <str>   Remote Hexaqueue controller URL  │
│                                             (or set HEXAQUEUE_CONTROLLER_URL │
│                                             / HEXAQUEUE_URL).                │
│ --help                              <bool>  Show this message and exit.      │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq node quarantine`

```text
Usage: hq node quarantine [OPTIONS] {node_id}

 Quarantine a node pending operator remediation

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    node_id      <str>  Target worker node ID [required]                    │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for node intervention      │
│ --context               -c      <str>   Named cluster context                │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq node ssh`

```text
Usage: hq node ssh [OPTIONS] {node_id}

 Open an administrative bastion terminal session on a worker node.

 Args:
     node_id: Target compute node worker ID or private IP.
     admin: Explicit administrative elevation confirmation.
     user: Requesting user identity.
     direct: Whether to connect directly via SSH jump host.
     jump_host: Public IP/hostname of jump host.
     jump_user: Administrative user on jump host.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Enforces least privilege: connecting to worker node underlying
 infrastructure
     requires explicit administrative elevation (--admin). Direct mode allows
     out-of-band rescue when the in-band controller API is unreachable.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    node_id      <str>  Target worker node ID or private IP to attach to    │
│                          [required]                                          │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for bastion shell access   │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --direct                        <bool>  Connect directly via SSH jump-host   │
│                                         through controller instead of        │
│                                         controller API session               │
│ --jump-host                     <str>   Jump host public IP/hostname for     │
│                                         direct connection                    │
│ --jump-user                     <str>   Jump host SSH user [default: ubuntu] │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq node uncordon`

```text
Usage: hq node uncordon [OPTIONS] {node_id}

 Clear cordon/drain flags so scheduling resumes on a node

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    node_id      <str>  Target worker node ID [required]                    │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for node intervention      │
│ --context               -c      <str>   Named cluster context                │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq nodes`

```text
Usage: hq nodes [OPTIONS]

 Display compute worker nodes telemetry and accelerator status.

 Args:
     format_type: Output format (table, json, markdown, plain, rich).
     user: Requesting user identity.
     admin: Explicit administrative elevation flag.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Surfaces real-time hardware telemetry per worker compute node.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq quota`

```text
Usage: hq quota [OPTIONS]

 Inspect hierarchical fair-share tree, historical usage, and quota allowances.

 Args:
     format_type: Output format (table, json, markdown, plain, rich).
     user: Requesting user identity.
     admin: Explicit administrative elevation flag.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Exposes fair-share tree and quota consumption under active multi-tenant
 hierarchy.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq release`

```text
Usage: hq release [OPTIONS] {job_id}

 Release an administrative hold on a job back to the queue.

 Args:
     job_id: Identifier of the blocked job to release.
     admin: Assert explicit administrative elevation.
     user: Requesting user identity.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Transitions job back to PENDING and re-enqueues into the priority
 scheduler queue.
     Requires explicit --admin elevation for cross-user mutations.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Job ID to release from administrative hold           │
│                         [required]                                           │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for cross-user release     │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq rerun`

```text
Usage: hq rerun [OPTIONS] COMMAND [ARGS]...

 Rerun failed or completed jobs and pipeline runs.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ job  Re-enqueue an individual terminal or blocked job.                       │
│ run  Re-enqueue failed or all jobs within an existing pipeline run.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq rerun job`

```text
Usage: hq rerun job [OPTIONS] {job_id}

 Re-enqueue an individual terminal or blocked job.

 Args:
     job_id: Unique job identifier.
     admin: Explicit administrative elevation.
     user: Requesting user identity.
     format_type: Output format (table, json, yaml, etc.).
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Clones the original JobSpec while resetting execution state and
     incrementing ``retry_count`` without resubmitting the entire run.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Job ID to rerun [required]                           │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for cross-user rerun       │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq rerun run`

```text
Usage: hq rerun run [OPTIONS] {run_id}

 Re-enqueue failed or all jobs within an existing pipeline run.

 Args:
     run_id: Pipeline run identifier.
     failed_only: When True, rerun only failed/timed-out/cancelled/blocked
 jobs.
     admin: Explicit administrative elevation.
     user: Requesting user identity.
     format_type: Output format (table, json, yaml, etc.).
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Preserves run identity and DAG dependencies so aggregate run status
     and GitHub commit status callbacks are re-evaluated once retried jobs
     complete.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    run_id      <str>  Run ID to rerun [required]                           │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --failed-only                   <bool>  Only rerun failed, timed-out,        │
│                                         cancelled, or blocked jobs           │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for cross-user rerun       │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq run`

```text
Usage: hq run [OPTIONS] COMMAND [ARGS]...

 Pipeline run management commands.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ submit  Submit a DAG pipeline definition file.                               │
│ list    List pipeline runs visible to the caller.                            │
│ cancel  Cancel an active pipeline run or hierarchical group subtree.         │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq run cancel`

```text
Usage: hq run cancel [OPTIONS] {run_id}

 Cancel an active pipeline run or hierarchical group subtree.

 Args:
     run_id: Pipeline run identifier.
     group: Optional slash-separated group path prefix to cancel only that
 subtree.
     admin: Explicit administrative elevation.
     user: Requesting user identity.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Enforces least privilege: administrative cancellation of runs submitted by
 other
     users requires explicit positive elevation (--admin). When ``--group`` is
 supplied,
     cancels only active jobs matching the hierarchical prefix without stopping
 sibling
     groups in the run.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    run_id      <str>  Run ID to cancel [required]                          │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --group                 -g      <str>   Optional slash-separated group path  │
│                                         prefix within the run (e.g.          │
│                                         'suite-a/unit')                      │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for cross-user             │
│                                         cancellation                         │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq run list`

```text
Usage: hq run list [OPTIONS]

 List pipeline runs visible to the caller.

 Args:
 limit: Maximum number of runs to return.
 user: Requesting user identity.
 admin: Administrative elevation flag.
 format_type: Output presentation format.
 url: Optional remote controller base URL.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --limit                 -l      <int range>            Max runs              │
│                                 [1<=x<=1000]           [default: 100]        │
│ --user                  -u      <str>                  Requesting user       │
│                                                        identity              │
│                                                        [default: default]    │
│ --admin                         <bool>                 Assert explicit       │
│                                                        administrative        │
│                                                        elevation             │
│ --format                -f      <str>                  Output presentation   │
│                                                        format (table, json,  │
│                                                        markdown, rich,       │
│                                                        plain, auto).         │
│                                                        [default: table]      │
│ --url,--controller-url          <str>                  Remote Hexaqueue      │
│                                                        controller URL (or    │
│                                                        set                   │
│                                                        HEXAQUEUE_CONTROLLER… │
│                                                        / HEXAQUEUE_URL).     │
│ --help                          <bool>                 Show this message and │
│                                                        exit.                 │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq run submit`

```text
Usage: hq run submit [OPTIONS] {spec_path}

 Submit a DAG pipeline definition file.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    spec_path      <path>  Path to pipeline YAML spec [required]            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --watch                 -w      <bool>       Watch run execution until       │
│                                              completion                      │
│ --free-tier                     <bool>       Enable Free-Tier Safety Mode    │
│                                              ($0.00 spend guard and strict   │
│                                              resource clamping)              │
│ --fail-fast                     <bool>       Cancel remaining                │
│                                              pending/running jobs on first   │
│                                              job failure                     │
│                                              [env var: HEXAQUEUE_FAIL_FAST]  │
│ --notify                -n      <list[str]>  Notification targets (e.g.      │
│                                              slack://..., pagerduty://...)   │
│ --notify-on                     <str>        Lifecycle triggers (e.g.        │
│                                              COMPLETED, FAILED, ERRORS, ALL) │
│                                              [default: ERRORS]               │
│ --format                -f      <str>        Output presentation format      │
│                                              (table, json, markdown, rich,   │
│                                              plain, auto).                   │
│                                              [default: table]                │
│ --user                  -u      <str>        Submitting user identity        │
│                                              [default: default]              │
│ --admin                         <bool>       Assert explicit administrative  │
│                                              elevation                       │
│ --url,--controller-url          <str>        Remote Hexaqueue controller URL │
│                                              (or set                         │
│                                              HEXAQUEUE_CONTROLLER_URL /      │
│                                              HEXAQUEUE_URL).                 │
│ --help                          <bool>       Show this message and exit.     │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq scan`

```text
Usage: hq scan [OPTIONS] COMMAND [ARGS]...

 Malware inspection, antivirus verification, and quarantine daemon

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ file    Inspect a local file for virus signatures and YARA heuristic         │
│         matches.                                                             │
│ daemon  Run the background security scanner worker daemon.                   │
│ ping    Check connectivity and responsiveness of security inspection         │
│         engines.                                                             │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq scan daemon`

```text
Usage: hq scan daemon [OPTIONS]

 Run the background security scanner worker daemon.

 Args:
     poll_interval: Loop sleep interval in seconds.
     quarantine_on_threat: Flag to quarantine or reject threats.

 Notes/Architectural Intent:
     Continuously polls for staged collateral bundles, verifies them against
     configured antivirus engines, and promotes or quarantines them.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --poll-interval  -i              <float>  Polling interval in seconds for    │
│                                           scan task queue                    │
│                                           [default: 1.0]                     │
│ --quarantine         --reject    <bool>   Whether to isolate threats in      │
│                                           quarantine vault or reject         │
│                                           outright                           │
│                                           [default: quarantine]              │
│ --help                           <bool>   Show this message and exit.        │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq scan file`

```text
Usage: hq scan file [OPTIONS] {file_path}

 Inspect a local file for virus signatures and YARA heuristic matches.

 Args:
     file_path: Path to target file on disk.
     clamav_socket: ClamAV socket path.
     yara_rule: Optional list of YARA rule paths.

 Notes/Architectural Intent:
     Executes immediate multi-engine scan on local target file without
 requiring
     a running server or collateral registration.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    file_path      <path>  Path to local file or artifact to scan           │
│                             [required]                                       │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --clamav-socket          <str>        Path to ClamAV UNIX domain socket      │
│                                       [default: /var/run/clamav/clamd.ctl]   │
│ --rule           -r      <list[str]>  Path to YARA rule file (.yar)          │
│ --help                   <bool>       Show this message and exit.            │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq scan ping`

```text
Usage: hq scan ping [OPTIONS]

 Check connectivity and responsiveness of security inspection engines.

 Args:
 clamav_socket: UNIX domain socket path for clamd.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --clamav-socket        <str>   Path to ClamAV UNIX domain socket             │
│                                [default: /var/run/clamav/clamd.ctl]          │
│ --help                 <bool>  Show this message and exit.                   │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq scanner`

```text
Usage: hq scanner [OPTIONS] COMMAND [ARGS]...

 Malware inspection, antivirus verification, and quarantine daemon

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ file    Inspect a local file for virus signatures and YARA heuristic         │
│         matches.                                                             │
│ daemon  Run the background security scanner worker daemon.                   │
│ ping    Check connectivity and responsiveness of security inspection         │
│         engines.                                                             │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq scanner daemon`

```text
Usage: hq scanner daemon [OPTIONS]

 Run the background security scanner worker daemon.

 Args:
     poll_interval: Loop sleep interval in seconds.
     quarantine_on_threat: Flag to quarantine or reject threats.

 Notes/Architectural Intent:
     Continuously polls for staged collateral bundles, verifies them against
     configured antivirus engines, and promotes or quarantines them.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --poll-interval  -i              <float>  Polling interval in seconds for    │
│                                           scan task queue                    │
│                                           [default: 1.0]                     │
│ --quarantine         --reject    <bool>   Whether to isolate threats in      │
│                                           quarantine vault or reject         │
│                                           outright                           │
│                                           [default: quarantine]              │
│ --help                           <bool>   Show this message and exit.        │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq scanner file`

```text
Usage: hq scanner file [OPTIONS] {file_path}

 Inspect a local file for virus signatures and YARA heuristic matches.

 Args:
     file_path: Path to target file on disk.
     clamav_socket: ClamAV socket path.
     yara_rule: Optional list of YARA rule paths.

 Notes/Architectural Intent:
     Executes immediate multi-engine scan on local target file without
 requiring
     a running server or collateral registration.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    file_path      <path>  Path to local file or artifact to scan           │
│                             [required]                                       │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --clamav-socket          <str>        Path to ClamAV UNIX domain socket      │
│                                       [default: /var/run/clamav/clamd.ctl]   │
│ --rule           -r      <list[str]>  Path to YARA rule file (.yar)          │
│ --help                   <bool>       Show this message and exit.            │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq scanner ping`

```text
Usage: hq scanner ping [OPTIONS]

 Check connectivity and responsiveness of security inspection engines.

 Args:
 clamav_socket: UNIX domain socket path for clamd.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --clamav-socket        <str>   Path to ClamAV UNIX domain socket             │
│                                [default: /var/run/clamav/clamd.ctl]          │
│ --help                 <bool>  Show this message and exit.                   │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq scheduling`

```text
Usage: hq [OPTIONS] COMMAND [ARGS]...
Try 'hq --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such command 'scheduling'.                                                │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq server`

```text
Usage: hq server [OPTIONS] COMMAND [ARGS]...

 Manage Hexaqueue central scheduler and HTTP/ASGI API server

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ start  Start Hexaqueue central scheduler and API server.                     │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq server start`

```text
Usage: hq server start [OPTIONS]

 Start Hexaqueue central scheduler and API server.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --config      -c              <str>   Path to TOML configuration file (e.g.  │
│                                       hexaqueue.toml)                        │
│ --host        -h              <str>   Bind host address [default: 0.0.0.0]   │
│ --port        -p              <int>   Bind port number [default: 8000]       │
│ --engine      -e              <str>   ASGI engine: 'uvicorn' or 'granian'    │
│                                       [default: uvicorn]                     │
│ --role        -r              <str>   Server role: 'all', 'gateway',         │
│                                       'worker-api', 'analytics', 'mcp',      │
│                                       'custom'                               │
│                                       [default: all]                         │
│ --interfaces                  <str>   Comma-separated interface list (e.g.   │
│                                       'runs,webhooks,collateral,mcp')        │
│ --mcp             --no-mcp    <bool>  Explicitly enable or disable MCP       │
│                                       driving adapter                        │
│ --workers     -w              <int>   Number of worker processes             │
│ --reload                      <bool>  Enable auto-reload on code changes     │
│ --help                        <bool>  Show this message and exit.            │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq stat`

```text
Usage: hq stat [OPTIONS]

 Display high-level cluster state and backlog statistics.

 Args:
     format_type: Output format (table, json, markdown, plain, rich).
     user: Requesting user identity.
     admin: Explicit administrative elevation flag.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Provides rapid cluster health and queue backlog telemetry.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq status`

```text
Usage: hq status [OPTIONS] {target_id}

 Check status of a run or job.

 Args:
     target_id: Identifier of the run or job to inspect.
     format_type: Chosen serialization output format.
     user: Requesting user identity.
     admin: Explicit administrative elevation flag.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Attempts run status resolution first, falling back to individual job
 inspection.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    target_id      <str>  Run ID or Job ID to inspect [required]            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --user                  -u      <str>   Requesting user identity             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq submit`

```text
Usage: hq submit [OPTIONS] {spec_path}

 Submit a workload run or suite definition file.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    spec_path      <path>  Path to pipeline YAML spec or suite definition   │
│                             file                                             │
│                             [required]                                       │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --watch                 -w      <bool>  Watch execution until completion     │
│ --free-tier                     <bool>  Enable Free-Tier Safety Mode         │
│ --fail-fast                     <bool>  Cancel remaining pending/running     │
│                                         jobs on first job failure            │
│                                         [env var: HEXAQUEUE_FAIL_FAST]       │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --user                  -u      <str>   Submitting user identity             │
│                                         [default: default]                   │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq suite`

```text
Usage: hq suite [OPTIONS] COMMAND [ARGS]...

 Manage and execute hierarchical suite workloads and parameter sweeps

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ run  Compile and submit a hierarchical suite workload.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq suite run`

```text
Usage: hq suite run [OPTIONS] {suite_file}

 Compile and submit a hierarchical suite workload.

 Args:
     suite_file: Path to YAML or JSON suite specification.
     user: Submitting user identity.
     admin: Administrative elevation flag.
     format_type: Chosen serialization output format.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Flattens multi-level parameter inheritance, matrix sweeps, and DAG
     dependencies, dispatching to the underlying execution engine.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    suite_file      <path>  Path to suite specification YAML or JSON file   │
│                              [required]                                      │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --user                  -u      <str>   User identity submitting the suite   │
│                                         workload                             │
│                                         [default: default]                   │
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation for privileged execution   │
│ --format                -f      <str>   Output presentation format (table,   │
│                                         json, markdown, rich, plain, auto).  │
│                                         [default: table]                     │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq team`

```text
Usage: hq team [OPTIONS] COMMAND [ARGS]...

 Manage teams, M:N memberships, and per-team lead roles

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ list           List teams accessible to the current user (all teams with     │
│                --admin).                                                     │
│ show           Show team metadata and member list.                           │
│ create         Create a team (requires admin/operator privileges).           │
│ delete         Delete a team and its memberships (requires admin/operator    │
│                privileges).                                                  │
│ add-member     Add a member to a team or update their per-team role.         │
│ remove-member  Remove a member from a team.                                  │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq team add-member`

```text
Usage: hq team add-member [OPTIONS] {team_id} {principal_id}

 Add a member to a team or update their per-team role.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    team_id           <str>  Target team ID [required]                      │
│ *    principal_id      <str>  Principal ID to add/update [required]          │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --role             <str>   Per-team role: 'member' or 'lead'                 │
│                            [default: member]                                 │
│ --context  -c      <str>                                                     │
│ --url      -u      <str>                                                     │
│ --admin            <bool>                                                    │
│ --help             <bool>  Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq team create`

```text
Usage: hq team create [OPTIONS] {team_id}

 Create a team (requires admin/operator privileges).

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    team_id      <str>  Unique team slug ID [required]                      │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ *  --name                 <str>   Human-readable team name [required]        │
│    --description          <str>   Optional description                       │
│    --context      -c      <str>                                              │
│    --url          -u      <str>                                              │
│    --help                 <bool>  Show this message and exit.                │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq team delete`

```text
Usage: hq team delete [OPTIONS] {team_id}

 Delete a team and its memberships (requires admin/operator privileges).

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    team_id      <str>  Team ID to delete [required]                        │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --context  -c      <str>                                                     │
│ --url      -u      <str>                                                     │
│ --help             <bool>  Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq team list`

```text
Usage: hq team list [OPTIONS]

 List teams accessible to the current user (all teams with --admin).

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --context  -c      <str>                                                     │
│ --url      -u      <str>                                                     │
│ --admin            <bool>                                                    │
│ --help             <bool>  Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq team remove-member`

```text
Usage: hq team remove-member [OPTIONS] {team_id} {principal_id}

 Remove a member from a team.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    team_id           <str>  Target team ID [required]                      │
│ *    principal_id      <str>  Principal ID to remove [required]              │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --context  -c      <str>                                                     │
│ --url      -u      <str>                                                     │
│ --admin            <bool>                                                    │
│ --help             <bool>  Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq team show`

```text
Usage: hq team show [OPTIONS] {team_id}

 Show team metadata and member list.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    team_id      <str>  Team ID to inspect [required]                       │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --context  -c      <str>                                                     │
│ --url      -u      <str>                                                     │
│ --admin            <bool>                                                    │
│ --help             <bool>  Show this message and exit.                       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq top`

```text
Usage: hq top [OPTIONS]

 Interactive live cluster and queue monitoring dashboard.

 Args:
     interval: Refresh period in seconds for live loop.
     once: Print static dashboard snapshot and exit immediately.
     user: Requesting user identity.
     admin: Explicit administrative elevation flag.
     url: Optional remote controller base URL.

 Notes/Architectural Intent:
     Composes cluster summary, node telemetry, and top running/queued jobs into
 a reactive view.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --interval              -i      <float>  Refresh interval in seconds         │
│                                          [default: 1.0]                      │
│ --once                  -1      <bool>   Print dashboard once and exit       │
│ --user                  -u      <str>    Requesting user identity            │
│                                          [default: default]                  │
│ --admin                         <bool>   Assert explicit administrative      │
│                                          elevation                           │
│ --url,--controller-url          <str>    Remote Hexaqueue controller URL (or │
│                                          set HEXAQUEUE_CONTROLLER_URL /      │
│                                          HEXAQUEUE_URL).                     │
│ --help                          <bool>   Show this message and exit.         │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq topology`

```text
Usage: hq topology [OPTIONS] COMMAND [ARGS]...

 Validate, diff, and plan declarative multi-CSP Hexaqueue topologies.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ plan   Validate a stack manifest, compute diffs, and render tfvars/diagrams. │
│ image  List, promote, and roll back pinned worker golden images.             │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq topology image`

```text
Usage: hq topology image [OPTIONS] COMMAND [ARGS]...

 List, promote, and roll back pinned worker golden images.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ list      List pinned active/previous pointers and optional live cloud       │
│           images.                                                            │
│ promote   Promote a candidate image to active and rotate prior active to     │
│           previous.                                                          │
│ rollback  Swap the active image pointer back to ``previous_image_id``.       │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq topology plan`

```text
Usage: hq topology plan [OPTIONS] {manifest_path}

 Validate a stack manifest, compute diffs, and render tfvars/diagrams.

 Args:
     manifest_path: Target topology manifest YAML/JSON path.
     diff_base: Optional baseline manifest path for diffing.
     live_path: Optional observed live topology manifest for drift/impact
 checks.
     redact: Replace concrete CSP names, IDs, and ports with role aliases.
     provider: Optional CSP filter for rendered OpenTofu variables.
     tfvars_out: Optional output path for `.tfvars` or `.tfvars.json`.
     diagram: Optional output path for SVG, PNG, or Mermaid diagram.
     mermaid_out: Optional output path for Mermaid diff source.
     output_format: Console output format (``table`` or ``json``).

 Raises:
     typer.Exit: With exit code 1 if manifest validation fails or PNG
         rendering is requested without Graphviz/``diagrams``.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    manifest_path      <path>  Path to declarative stack topology manifest  │
│                                 (YAML or JSON).                              │
│                                 [required]                                   │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --diff               <path>                      Baseline topology manifest  │
│                                                  to diff against.            │
│ --live               <path>                      Observed live topology      │
│                                                  manifest for envelope       │
│                                                  drift/impact checks.        │
│ --redact             <bool>                      Replace concrete CSP        │
│                                                  names/IDs/ports with role   │
│                                                  aliases in diagrams.        │
│ --provider           <AWS|AZURE|GCP|LOCAL|OCI|O  Optional CSP filter when    │
│                      NPREM>                      rendering OpenTofu          │
│                                                  variables.                  │
│ --tfvars-out         <path>                      Write OpenTofu variables to │
│                                                  a .tfvars or .tfvars.json   │
│                                                  file.                       │
│ --diagram            <path>                      Write topology diagram      │
│                                                  (extension controls format: │
│                                                  .svg, .png, .mmd).          │
│ --mermaid-out        <path>                      Write Mermaid flowchart     │
│                                                  diff source to a file.      │
│ --format             <str>                       Output format: table or     │
│                                                  json.                       │
│                                                  [default: table]            │
│ --help               <bool>                      Show this message and exit. │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq why`

```text
Usage: hq why [OPTIONS] {job_id}

 Explain why a job is currently waiting in the queue.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    job_id      <str>  Job ID to explain [required]                         │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --admin                         <bool>  Assert explicit administrative       │
│                                         elevation                            │
│ --user                  -u      <str>   Requesting username                  │
│                                         [default: default]                   │
│ --url,--controller-url          <str>   Remote Hexaqueue controller URL (or  │
│                                         set HEXAQUEUE_CONTROLLER_URL /       │
│                                         HEXAQUEUE_URL).                      │
│ --help                          <bool>  Show this message and exit.          │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### `hq workflow`

```text
Usage: hq workflow [OPTIONS] COMMAND [ARGS]...

 Hexaflow distributed workflow orchestration and cluster scheduling commands.

╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --help        <bool>  Show this message and exit.                            │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Commands ───────────────────────────────────────────────────────────────────╮
│ submit  Submit a workflow definition for distributed cluster execution.      │
│ status  Inspect status, checkpoints, and staged artifacts for a workflow     │
│         run.                                                                 │
│ resume  Resume execution of a suspended workflow run from its latest         │
│         checkpoints.                                                         │
│ abort   Abort an active or suspended workflow, unwinding step compensations  │
│         in reverse order.                                                    │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq workflow abort`

```text
Usage: hq workflow abort [OPTIONS] {run_id} {target}

 Abort an active or suspended workflow, unwinding step compensations in reverse
 order.

 Args:
 run_id: Run identifier to abort.
 target: Workflow file specifier containing compensations.
 db_path: SQLite state database path.
 format_type: Output presentation format.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    run_id      <str>  Workflow run identifier to abort [required]          │
│ *    target      <str>  Path to workflow file [required]                     │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --db              <str>   Path to SQLite state database                      │
│                           [default: .hexaflow/state.db]                      │
│ --format  -f      <str>   Output presentation format (table, json, markdown, │
│                           rich, plain, auto).                                │
│                           [default: table]                                   │
│ --help            <bool>  Show this message and exit.                        │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq workflow in`

```text
Usage: hq workflow [OPTIONS] COMMAND [ARGS]...
Try 'hq workflow --help' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ No such command 'in'.                                                        │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq workflow resume`

```text
Usage: hq workflow resume [OPTIONS] {run_id} {target}

 Resume execution of a suspended workflow run from its latest checkpoints.

 Args:
 run_id: Suspended run identifier.
 target: Target workflow file specifier.
 inputs: Optional patch inputs.
 skip_steps: Optional step names to skip.
 db_path: SQLite state database path.
 format_type: Output presentation format.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    run_id      <str>  Suspended workflow run identifier [required]         │
│ *    target      <str>  Path to workflow file, e.g. 'pipeline.py' or         │
│                         'pipeline.py:my_flow'                                │
│                         [required]                                           │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --inputs  -i      <str>        Patch inputs for resuming step frontier       │
│ --skip            <list[str]>  Step names to explicitly skip                 │
│ --db              <str>        Path to SQLite state database                 │
│                                [default: .hexaflow/state.db]                 │
│ --format  -f      <str>        Output presentation format (table, json,      │
│                                markdown, rich, plain, auto).                 │
│                                [default: table]                              │
│ --help            <bool>       Show this message and exit.                   │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq workflow status`

```text
Usage: hq workflow status [OPTIONS] {run_id}

 Inspect status, checkpoints, and staged artifacts for a workflow run.

 Args:
 run_id: Run identifier to query.
 db_path: SQLite state store database path.
 format_type: Output presentation format.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    run_id      <str>  Workflow execution run identifier to inspect         │
│                         [required]                                           │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --db              <str>   Path to SQLite state database                      │
│                           [default: .hexaflow/state.db]                      │
│ --format  -f      <str>   Output presentation format (table, json, markdown, │
│                           rich, plain, auto).                                │
│                           [default: table]                                   │
│ --help            <bool>  Show this message and exit.                        │
╰──────────────────────────────────────────────────────────────────────────────╯
```

#### `hq workflow submit`

```text
Usage: hq workflow submit [OPTIONS] {target}

 Submit a workflow definition for distributed cluster execution.

 Args:
 target: Target file path or specifier.
 inputs: Optional JSON inputs string.
 notify: Optional list of notification destination URLs.
 notify_on: Comma- or pipe-separated lifecycle triggers.
 db_path: SQLite state store database path.
 watch: Whether to block and watch until terminal completion.
 format_type: Output presentation format.

╭─ Arguments ──────────────────────────────────────────────────────────────────╮
│ *    target      <str>  Path to workflow file, e.g. 'pipeline.py' or         │
│                         'pipeline.py:my_flow'                                │
│                         [required]                                           │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─ Options ────────────────────────────────────────────────────────────────────╮
│ --inputs     -i      <str>        JSON dictionary of initial inputs          │
│ --notify     -n      <list[str]>  Notification targets (e.g. slack://...,    │
│                                   pagerduty://...)                           │
│ --notify-on          <str>        Lifecycle triggers (e.g. COMPLETED,        │
│                                   FAILED, ERRORS, ALL)                       │
│                                   [default: ERRORS]                          │
│ --db                 <str>        Path to SQLite state database              │
│                                   [default: .hexaflow/state.db]              │
│ --watch      -w      <bool>       Watch workflow execution until completion  │
│ --format     -f      <str>        Output presentation format (table, json,   │
│                                   markdown, rich, plain, auto).              │
│                                   [default: table]                           │
│ --help               <bool>       Show this message and exit.                │
╰──────────────────────────────────────────────────────────────────────────────╯
```
