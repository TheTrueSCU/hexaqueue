"""Instance pool configuration, state, and autoscaling domain models.

Notes/Architectural Intent:
    Defines foundational abstractions for managing self-scaling compute instance
    pools across Cloud Service Providers (AWS ASG, GCP MIG, Azure VMSS).
    Maintains capacity bounds, capability tagging for hardware-aware scheduling,
    and autoscaler decisions with budget throttling guards.
"""

from datetime import UTC, datetime
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from hexaqueue_core.domain.config import CspProvider


class InstancePoolState(BaseModel):
    """Snapshot of an active or managed cloud compute instance pool.

    Args:
        pool_id: Unique pool identifier (e.g. ASG name, MIG URL, VMSS name).
        display_name: Optional human-readable CSP pool display name.
        provider: Target Cloud Service Provider.
        min_nodes: Minimum pool scaling floor (e.g. 0 for scale-from-zero).
        max_nodes: Maximum pool scaling ceiling.
        desired_nodes: Desired node count configured on the CSP pool.
        current_nodes: Currently provisioned instance count.
        ready_nodes: Active nodes joined to cluster and ready for scheduling.
        spot_nodes: Number of active spot/preemptible instances.
        capability_tags: Capability tags supported by this pool (e.g. 'os:windows', 'gpu:a100').
        idle_drain_seconds: Inactivity cooldown in seconds before scaling to zero.
        updated_at: Timestamp in UTC of state snapshot.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    capability_tags: frozenset[str] = Field(
        default_factory=frozenset,
        description="Capability tags matching job requirement selectors",
    )
    current_nodes: int = Field(
        default=0, ge=0, description="Currently launched instance count"
    )
    desired_nodes: int = Field(
        default=0, ge=0, description="Target capacity requested from CSP"
    )
    display_name: str | None = Field(
        default=None,
        description="Optional human-readable CSP pool display name",
    )
    idle_drain_seconds: int = Field(
        default=300, ge=0, description="Idle cooldown before scale-to-zero"
    )
    max_nodes: int = Field(default=10, ge=0, description="Upper bound instance ceiling")
    min_nodes: int = Field(default=0, ge=0, description="Lower bound instance floor")
    pool_id: str = Field(description="Unique pool identifier")
    provider: CspProvider = Field(description="Associated CSP Provider")
    ready_nodes: int = Field(
        default=0, ge=0, description="Healthy nodes ready to accept tasks"
    )
    spot_nodes: int = Field(
        default=0, ge=0, description="Count of spot or preemptible instances"
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Snapshot timestamp in UTC",
    )

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        """Validate non-empty pool_id and scaling boundary ordering.

        Returns:
            Validated instance.

        Raises:
            ValueError: If pool_id is empty or min_nodes exceeds max_nodes.
        """
        if not self.pool_id.strip():
            msg = "pool_id cannot be empty"
            raise ValueError(msg)
        if self.min_nodes > self.max_nodes:
            msg = f"min_nodes ({self.min_nodes}) cannot exceed max_nodes ({self.max_nodes})"
            raise ValueError(msg)
        return self


class PoolScaleRequest(BaseModel):
    """Request payload to resize an instance pool.

    Args:
        pool_id: Target instance pool identifier.
        target_nodes: Target node count requested.
        reason: Operational explanation for the scaling action.
        mesh_auth_key: Optional single-use ephemeral mesh join key minted by the
            controller for this scale-up operation. Excluded from serialization
            and ``repr`` so secret material never leaks into logs or API payloads.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    mesh_auth_key: SecretStr | None = Field(
        default=None,
        exclude=True,
        repr=False,
        description="Optional ephemeral single-use mesh auth key for scale-up",
    )
    pool_id: str = Field(description="Target instance pool identifier")
    reason: str = Field(default="Queue demand scaling", description="Scaling reason")
    target_nodes: int = Field(ge=0, description="Target node count")

    @model_validator(mode="after")
    def validate_invariants(self) -> Self:
        """Validate non-empty pool_id.

        Returns:
            Validated instance.

        Raises:
            ValueError: If pool_id is empty.
        """
        if not self.pool_id.strip():
            msg = "pool_id cannot be empty"
            raise ValueError(msg)
        return self


class PoolScaleResult(BaseModel):
    """Result of an instance pool resize operation.

    Args:
        pool_id: Target instance pool identifier.
        previous_nodes: Node count prior to resize.
        target_nodes: New target node count applied to CSP.
        success: Whether the resizing call succeeded.
        message: Informational or error message from the CSP driver.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    message: str = Field(default="", description="Driver execution status message")
    pool_id: str = Field(description="Target instance pool identifier")
    previous_nodes: int = Field(ge=0, description="Node count prior to resize")
    success: bool = Field(description="Whether scaling succeeded")
    target_nodes: int = Field(ge=0, description="Target node count applied")


class AutoscalerDecision(BaseModel):
    """Decision output generated by the queue-depth and budget autoscaler.

    Args:
        pool_id: Target instance pool identifier.
        action: Decided action ('SCALE_UP', 'SCALE_DOWN', 'NOOP', 'THROTTLED_BUDGET').
        current_nodes: Currently provisioned nodes.
        target_nodes: Proposed target nodes.
        pending_jobs: Number of pending jobs matching pool capabilities.
        reason: Detailed justification for the autoscaler decision.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    action: str = Field(description="Autoscaler action taken")
    current_nodes: int = Field(ge=0, description="Current node count")
    pending_jobs: int = Field(ge=0, description="Matching pending job count")
    pool_id: str = Field(description="Target pool identifier")
    reason: str = Field(description="Reason for decision")
    target_nodes: int = Field(ge=0, description="Target node count")


class ClusterScalingSnapshot(BaseModel):
    """Cached burst-pool scaling, autoscaler decision, and circuit-breaker snapshot.

    Args:
        pool_id: Primary burst pool identifier, if configured.
        pool_ids: Ordered list of configured burst pool identifiers.
        pool_state: Latest InstancePoolState for the active/primary pool.
        pool_states: Per-pool InstancePoolState snapshots keyed by pool_id.
        pool_decisions: Latest AutoscalerDecision per pool_id.
        csp_lifecycle_state: Human-readable CSP pool lifecycle state.
        scale_up_started_at: Epoch seconds when current unfulfilled scale-up began.
        scale_up_elapsed_seconds: Elapsed wait seconds since scale-up began.
        scale_up_grace_seconds: Configured grace threshold before tripping circuit breaker.
        scaling_status: Normalized status ('IDLE', 'SCALING_UP', 'STALLED', 'READY', 'DEGRADED').
        last_decision: Most recent AutoscalerDecision emitted during reconciliation.
        last_decision_at: UTC timestamp of the most recent AutoscalerDecision.
        pool_circuit: Primary pool circuit-breaker status dictionary.
        pool_circuits: Per-pool circuit-breaker status dictionaries keyed by pool_id.
        budget_strategy: Active CreditPacingPolicy strategy string, if configured.
        recommended_max_nodes: Budget-paced maximum node recommendation, if available.
        pending_slices: Unleased pending slice count in coordinator queue.
        active_leases: Currently leased slice count.
        active_workers: Active worker count within heartbeat window.
        updated_at: UTC timestamp when this snapshot was materialized.

    Notes/Architectural Intent:
        Materialized by SliceLeaseCoordinator from in-memory reconciliation state
        plus a low-frequency CSP refresh TTL so 2s dashboard polling never spams
        cloud provider APIs.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    accepting_jobs: bool = Field(
        default=True, description="Whether cluster intake is accepting new jobs"
    )
    active_leases: int = Field(default=0, ge=0, description="Active slice lease count")
    active_workers: int = Field(default=0, ge=0, description="Active worker count")
    budget_strategy: str | None = Field(
        default=None, description="Active budget pacing strategy"
    )
    csp_lifecycle_state: str | None = Field(
        default=None, description="CSP pool lifecycle state label"
    )
    intake_pause_reason: str | None = Field(
        default=None,
        description="Optional operator reason when cluster job intake is paused",
    )
    last_decision: AutoscalerDecision | None = Field(
        default=None, description="Latest AutoscalerDecision emitted"
    )
    last_decision_at: datetime | None = Field(
        default=None, description="UTC timestamp of latest AutoscalerDecision"
    )
    pending_slices: int = Field(default=0, ge=0, description="Pending slice count")
    pool_circuit: dict[str, object] = Field(
        default_factory=dict, description="Primary pool circuit-breaker status"
    )
    pool_circuits: dict[str, dict[str, object]] = Field(
        default_factory=dict, description="Per-pool circuit-breaker status map"
    )
    pool_decisions: dict[str, AutoscalerDecision] = Field(
        default_factory=dict, description="Latest AutoscalerDecision per pool_id"
    )
    pool_id: str | None = Field(default=None, description="Primary pool identifier")
    pool_ids: list[str] = Field(
        default_factory=list, description="Ordered configured pool identifiers"
    )
    pool_state: InstancePoolState | None = Field(
        default=None, description="Latest InstancePoolState snapshot"
    )
    pool_states: dict[str, InstancePoolState] = Field(
        default_factory=dict,
        description="Per-pool InstancePoolState snapshots keyed by pool_id",
    )
    recommended_max_nodes: int | None = Field(
        default=None, ge=0, description="Budget-paced maximum node recommendation"
    )
    scale_up_elapsed_seconds: float | None = Field(
        default=None, ge=0.0, description="Elapsed wait seconds for active scale-up"
    )
    scale_up_grace_seconds: float = Field(
        default=180.0, ge=0.0, description="Configured scale-up grace threshold"
    )
    scale_up_started_at: float | None = Field(
        default=None, description="Epoch timestamp when active scale-up started"
    )
    scaling_status: str = Field(
        default="IDLE", description="Normalized scaling status label"
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Snapshot materialization timestamp in UTC",
    )


__all__ = [
    "AutoscalerDecision",
    "ClusterScalingSnapshot",
    "InstancePoolState",
    "PoolScaleRequest",
    "PoolScaleResult",
]
