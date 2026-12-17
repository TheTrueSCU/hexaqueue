"""Cluster health, scheduling, node, and metrics CQRS contracts."""

from datetime import UTC, datetime
from typing import Any

from hexastack_core.domain import Command, Generic, Query
from pydantic import BaseModel, ConfigDict, Field

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.node import ComputeNodeProfile
from hexaqueue_core.domain.retry import DeadLetterRecord


class GetClusterHealthQuery(Query):
    """Query to retrieve point-in-time cluster capacity and health report.

    Args:
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class GetRunStatusQuery(Query):
    """Query to retrieve execution status of a pipeline run.

    Args:
        run_id: Pipeline run identifier.
        user_id: Identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    run_id: str = Field(description="Pipeline run identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


class GetJobQuery(Query):
    """Query to inspect a single job specification and status.

    Args:
        job_id: Unique job identifier.
        user_id: Identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    job_id: str = Field(description="Job identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


class ListJobsQuery(Query):
    """Query to list registered jobs.

    Args:
        run_id: Optional run identifier filter.
        user_id: Identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    run_id: str | None = Field(default=None, description="Optional run ID filter")
    user_id: str = Field(default="default", description="Requesting user identity")


class ListRunsQuery(Query):
    """Query to list registered pipeline runs.

    Args:
        user_id: Identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
        limit: Maximum number of runs to return.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    limit: int = Field(default=100, ge=1, le=1000, description="Max runs to return")
    user_id: str = Field(default="default", description="Requesting user identity")


class ExplainJobQuery(Query):
    """Query to retrieve diagnostic explainability reasoning for a job's placement.

    Args:
        job_id: Target job identifier.
        requesting_user: User identity querying explanation.
        is_admin: Whether administrative visibility is requested.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_admin: bool = Field(
        default=False, description="Explicit administrative visibility flag"
    )
    job_id: str = Field(description="Job identifier to diagnose")
    requesting_user: str = Field(
        default="default", description="Requesting user identity"
    )


class GetFairShareTreeQuery(Query):
    """Query to retrieve the hierarchical fair-share tree report.

    Args:
        requesting_user: Identity of requesting actor.
        is_admin: Whether administrative unmasked tree is requested.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_admin: bool = Field(
        default=False, description="Explicit administrative visibility flag"
    )
    requesting_user: str = Field(
        default="default", description="Requesting user identity"
    )


class ClusterStatsReport(Generic):
    """Aggregate cluster state, backlog, and worker capacity metrics.

    Args:
        active_workers: Count of active worker daemons.
        blocked_jobs: Count of blocked jobs.
        completed_jobs: Count of completed jobs.
        failed_jobs: Count of failed jobs.
        pending_jobs: Count of pending jobs.
        running_jobs: Count of running jobs.
        timestamp: Stats snapshot timestamp.
        total_jobs: Total jobs count.
        total_runs: Total runs count.

    Notes/Architectural Intent:
        Represents aggregate queue backlog and compute capacity snapshot returned
        by GetQueueStatsQuery.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    active_workers: int = Field(
        default=1, ge=0, description="Active worker daemons count"
    )
    blocked_jobs: int = Field(default=0, ge=0, description="Blocked jobs count")
    completed_jobs: int = Field(default=0, ge=0, description="Completed jobs count")
    failed_jobs: int = Field(default=0, ge=0, description="Failed jobs count")
    pending_jobs: int = Field(default=0, ge=0, description="Pending jobs count")
    running_jobs: int = Field(default=0, ge=0, description="Running jobs count")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Stats snapshot timestamp",
    )
    total_jobs: int = Field(default=0, ge=0, description="Total jobs count")
    total_runs: int = Field(default=0, ge=0, description="Total runs count")


class GetQueueStatsQuery(Query):
    """Query to retrieve aggregate cluster queue backlog and utilization statistics.

    Args:
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class GetNodesQuery(Query):
    """Query to retrieve telemetry pulses and hardware status of compute worker nodes.

    Args:
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class ListComputeNodesQuery(Query):
    """Query to list registered compute worker node profiles.

    Args:
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class NodesReport(BaseModel):
    """Report summarizing active and registered compute worker nodes.

    Args:
        nodes: List of compute node profiles.
        total_nodes: Total count of registered nodes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    nodes: list[ComputeNodeProfile] = Field(
        default_factory=list, description="Registered compute node profiles"
    )
    total_nodes: int = Field(ge=0, description="Total node count")


class RegisterNodeCommand(Command):
    """Command to register a compute worker node with the central controller.

    Args:
        profile: Compute node profile including tier, capacity, and cached collateral.
        user_id: Identity of registering worker or orchestrator.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    profile: ComputeNodeProfile = Field(description="Worker node profile")
    user_id: str = Field(default="worker", description="Registering user or agent")


class HeartbeatNodeCommand(Command):
    """Command to emit a heartbeat pulse and synchronize active node state.

    Args:
        worker_id: Unique worker node identifier.
        active_job_ids: List of job identifiers currently in-flight on the node.
        cached_collateral_hashes: List of CAS SHA-256 hashes present in local disk cache.
        user_id: Identity of reporting worker.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    active_job_ids: list[str] = Field(
        default_factory=list, description="Active executing job identifiers"
    )
    cached_collateral_hashes: list[str] = Field(
        default_factory=list, description="Locally cached CAS hashes"
    )
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="worker", description="Reporting worker identifier")
    worker_id: str = Field(description="Unique worker node identifier")


class GetDeadLetterQueueQuery(Query):
    """Query to inspect exhausted and dead-lettered job records.

    Args:
        limit: Maximum number of dead-letter records to retrieve.
        user_id: Identity of requesting user or operator.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    limit: int = Field(default=50, ge=1, description="Maximum records to return")
    user_id: str = Field(default="default", description="Requesting user identity")


class DeadLetterQueueReport(BaseModel):
    """Report detailing dead-lettered jobs and diagnostic root causes.

    Args:
        records: List of DeadLetterRecord entries.
        total_count: Total count of preserved dead-lettered records.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    records: list[DeadLetterRecord] = Field(
        default_factory=list, description="Diagnostic dead-letter records"
    )
    total_count: int = Field(ge=0, description="Total dead-lettered count")


class SimulatePlacementQuery(Query):
    """Query to perform speculative dry-run placement simulation without cluster side-effects.

    Args:
        candidate_jobs: Candidate job specifications to evaluate for placement.
        collateral_hash_map: Optional mapping of collateral IDs to CAS hashes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidate_jobs: list[JobSpec] = Field(description="Candidate jobs to simulate")
    collateral_hash_map: dict[str, str] = Field(
        default_factory=dict, description="Collateral ID to CAS hash mapping"
    )


class ClusterMetricsReport(BaseModel):
    """Aggregated cluster hardware utilization and failure trend metrics.

    Args:
        window_hours: Rolling historical analytics window in hours.
        node_utilization_p50: 50th percentile compute node CPU utilization.
        node_utilization_p95: 95th percentile compute node CPU utilization.
        node_utilization_p99: 99th percentile compute node CPU utilization.
        gpu_idle_pct: Percentage of allocated GPUs idling.
        error_rate_by_classification: Error frequency distribution across categories.
        dlq_trends: Historical trend of dead-letter queue records.
        total_jobs_evaluated: Total number of jobs evaluated in metric window.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    dlq_trends: list[dict[str, Any]] = Field(
        default_factory=list, description="Dead-letter queue retry failure trends"
    )
    error_rate_by_classification: dict[str, float] = Field(
        default_factory=dict,
        description="Error rate broken down by classification type",
    )
    gpu_idle_pct: float = Field(
        default=0.0, description="Percentage of cluster GPU capacity unutilized"
    )
    node_utilization_p50: float = Field(
        default=0.0, description="50th percentile node CPU utilization percentage"
    )
    node_utilization_p95: float = Field(
        default=0.0, description="95th percentile node CPU utilization percentage"
    )
    node_utilization_p99: float = Field(
        default=0.0, description="99th percentile node CPU utilization percentage"
    )
    total_jobs_evaluated: int = Field(
        default=0, description="Total jobs included in metric window"
    )
    window_hours: int = Field(description="Rolling time window in hours")


class GetClusterMetricsQuery(Query):
    """Query to compute zero-copy columnar cluster utilization and error rate trends.

    Args:
        window_hours: Rolling historical analytics time window in hours.
        format: Desired export format ('json', 'arrow_ipc', 'parquet', 'csv').
        user_id: Natural requesting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    format: str = Field(
        default="json", description="Export format: json, arrow_ipc, parquet, csv"
    )
    user_id: str = Field(default="default", description="Requesting user identity")
    window_hours: int = Field(
        default=24, ge=1, description="Rolling time window in hours"
    )


class GetClusterScalingQuery(Query):
    """Query to retrieve cached burst-pool scaling, autoscaler, and circuit state.

    Args:
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class ReconcileCapacityCommand(Command):
    """Command to trigger immediate burst-pool autoscaler reconciliation.

    Args:
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class SetClusterIntakeCommand(Command):
    """Command to pause or resume cluster job intake for local-runner fallback.

    Args:
        accepting_jobs: Whether the cluster should accept new jobs.
        reason: Optional operator reason when pausing job intake.
        user_id: Identity of requesting actor.
        elevate: Explicit operator/admin privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    accepting_jobs: bool = Field(
        default=True, description="Whether cluster intake accepts new jobs"
    )
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    reason: str | None = Field(
        default=None, description="Optional reason when pausing job intake"
    )
    user_id: str = Field(default="default", description="Requesting user identity")
