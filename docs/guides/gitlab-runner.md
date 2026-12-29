# GitLab CI/CD Custom Executor Guide (`hexaqueue-gitlab-runner`)

!!! note "Work in Progress"
    This guide is a stub outlining the core executor lifecycle and configuration. End-to-end walkthroughs, runner hardening, and troubleshooting will be expanded in a follow-up update.

> Run GitLab CI/CD pipeline jobs on Hexaqueue worker pools using the Custom Executor driver (`prepare`, `run`, `cleanup`).

## Overview

`hexaqueue-gitlab-runner` translates GitLab Runner Custom Executor lifecycle stages into isolated Hexaqueue jobs, letting teams share one compute pool across GitLab CI, GitHub Actions, and batch HPC workloads.

## Installation

```bash
uv add hexaqueue-gitlab-runner
```

## Executor Lifecycle

| GitLab Stage | Hexaqueue Action |
|---|---|
| `prepare_exec` | Validates cluster connectivity, resolves resource claims, and reserves a worker slot or CAS collateral bundle. |
| `run_exec` | Submits the generated GitLab job script as a Hexaqueue job and streams stdout/stderr logs back to GitLab. |
| `cleanup_exec` | Releases the worker lease and cleans up ephemeral scratch storage. |

## `config.toml` Outline

```toml
[[runners]]
  name = "hexaqueue-custom-executor"
  url = "https://gitlab.example.com"
  token = "<runner-token>"
  executor = "custom"
  [runners.custom]
    prepare_exec = "hq-gitlab-runner"
    prepare_args = ["prepare"]
    run_exec = "hq-gitlab-runner"
    run_args = ["run"]
    cleanup_exec = "hq-gitlab-runner"
    cleanup_args = ["cleanup"]
```

For package details and architecture, see [`packages/hexaqueue_gitlab_runner/README.md`](https://github.com/TheTrueSCU/hexaqueue/blob/main/packages/hexaqueue_gitlab_runner/README.md).
