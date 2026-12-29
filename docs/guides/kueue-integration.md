# Kubernetes Batch & Kueue Bridge Guide (`hexaqueue-kueue`)

!!! note "Work in Progress"
    This guide is a stub outlining the concept mapping and high-level deployment flow. Complete manifests, RBAC examples, and troubleshooting will be expanded in a follow-up update.

> Bridge Hexaqueue scheduling pools with Kubernetes `batch/v1` Jobs and [Kueue](https://kueue.sigs.k8s.io/) workload queues.

## Overview

`hexaqueue-kueue` maps Hexaqueue `JobSpec` resource requests and fair-share constraints onto Kubernetes `batch/v1` Jobs and Kueue `Workload` objects, allowing existing Kubernetes clusters to participate as burst or dedicated compute targets.

## Installation

```bash
uv add hexaqueue-kueue
```

## Mapping Concepts

| Hexaqueue Concept | Kubernetes / Kueue Equivalent |
|---|---|
| `JobSpec` | `batch/v1` `Job` |
| `ResourceRequirements` (CPU, RAM, GPU) | Container `resources.requests` / `limits` |
| Pool / Team Fair-Share Queue | Kueue `LocalQueue` / `ClusterQueue` |
| Walltime / Cancellation | `activeDeadlineSeconds` / `Job` deletion |

## Typical Deployment Flow

1. Deploy Kueue and define `ClusterQueue` / `LocalQueue` resources matching your Hexaqueue team/pool topology.
2. Configure `hexaqueue-kueue` with cluster kubeconfig/in-cluster ServiceAccount credentials scoped strictly to the target namespace(s).
3. Submit workloads through `hq run submit` or the REST API targeting the Kubernetes-backed pool; the bridge reconciles job state and streams pod logs back to Hexaqueue.

For package details and architecture, see [`packages/hexaqueue_kueue/README.md`](https://github.com/TheTrueSCU/hexaqueue/blob/main/packages/hexaqueue_kueue/README.md).
