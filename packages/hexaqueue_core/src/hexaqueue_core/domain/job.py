"""Job and Task domain entity definitions.

Notes/Architectural Intent:
    Represents concrete leaf executable tasks with their resource requirements,
    command line arguments, environment variables, collateral attachments, and
    lifecycle status tracking.
"""

from datetime import UTC, datetime
from typing import Self

from hexastack_core.domain import Generic
from pydantic import BaseModel, ConfigDict, Field, model_validator

from hexaqueue_core.domain.container import ContainerSpec
from hexaqueue_core.domain.lifecycle import JobState, JobStatus, TerminalOutcome
from hexaqueue_core.domain.notification import NotificationPolicy
from hexaqueue_core.domain.resources import ResourceRequirements
from hexaqueue_core.domain.retry import JobRetryPolicy
from hexaqueue_core.domain.vm import VmSpec


class JobLifecycleEvent(BaseModel):
    """Immutable timestamped lifecycle transition event for timeline rendering.

    Args:
        state: JobState entered at this transition.
        timestamp: UTC timestamp when the transition occurred.
        outcome: Optional TerminalOutcome when entering DONE.
        reason: Optional human-readable transition reason (e.g. held, preempted).
        worker_id: Optional worker node ID associated with this transition.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: TerminalOutcome | None = Field(
        default=None, description="Optional terminal outcome"
    )
    reason: str | None = Field(default=None, description="Optional transition reason")
    state: JobState = Field(description="Lifecycle state entered")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Transition timestamp in UTC",
    )
    worker_id: str | None = Field(
        default=None, description="Optional associated worker ID"
    )


class JobSpec(Generic):
    """Specification of a concrete leaf job to be dispatched and executed.

    Args:
        id: Globally unique job identifier (e.g. 'job_482910').
        run_id: Root parent run identifier.
        name: Human-readable job name or test identifier.
        command: Executable command string or entrypoint.
        args: List of command-line arguments.
        env: Dictionary of environment variables.
        group_path: Hierarchical group path segments from outermost to innermost.
        resources: Compute and hardware requirements.
        collateral_ids: Associated collateral bundle IDs required by this job.
        tags: Categorization tags for node affinity and filtering.
        notifications: Optional notification policies for lifecycle events.
        last_checkpoint_id: Snapshot checkpoint identifier if checkpointable.
        timeout_seconds: Optional per-job execution timeout in seconds.
        deadline_at: Optional UTC deadline timestamp computed when running.
        running_at: Optional UTC timestamp when job entered RUNNING state.
        completed_at: Optional UTC timestamp when job reached DONE state.
        status: Current lifecycle state and history.
        created_at: Creation timestamp in UTC.
        updated_at: Last update timestamp in UTC.

    Notes/Architectural Intent:
        Stores immutable leaf task metadata including optional ``group_path``
        hierarchy segments preserved from group/suite compilation so runs trees
        and subtree cancellation operate on logical hierarchy prefixes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(description="Unique job identifier")
    run_id: str = Field(description="Associated root run ID")
    name: str = Field(description="Job name")
    command: str = Field(description="Executable command")
    args: list[str] = Field(default_factory=list, description="Command arguments")
    env: dict[str, str] = Field(
        default_factory=dict, description="Environment variables"
    )
    group_path: tuple[str, ...] = Field(
        default=(),
        description="Hierarchical group path segments from outermost to innermost (e.g. ('slice-01',))",
    )
    resources: ResourceRequirements = Field(
        default_factory=ResourceRequirements, description="Resource requirements"
    )
    collateral_ids: list[str] = Field(
        default_factory=list, description="Required collateral bundle IDs"
    )
    tags: list[str] = Field(
        default_factory=list, description="Affinity & placement tags"
    )
    notifications: list[NotificationPolicy] = Field(
        default_factory=list, description="Notification policies"
    )
    user: str = Field(default="default", description="User identifier or account")
    owner: str = Field(default="default", description="Owner identity")
    priority: int = Field(
        default=100, description="Base priority level (higher runs sooner)"
    )
    checkpointable: bool = Field(
        default=False,
        description="Whether job can be safely checkpointed upon preemption",
    )
    priority_bonus: float = Field(
        default=0.0, description="Compensatory priority boost granted upon preemption"
    )
    container: ContainerSpec | None = Field(
        default=None, description="Optional container execution specification"
    )
    vm: VmSpec | None = Field(
        default=None, description="Optional virtual machine execution specification"
    )
    retry_policy: JobRetryPolicy = Field(
        default_factory=JobRetryPolicy,
        description="Automatic retry and recovery policy",
    )
    attempt_number: int = Field(
        default=1, ge=1, description="1-indexed execution attempt number for this job"
    )
    retry_count: int = Field(
        default=0, ge=0, description="Total execution attempts executed"
    )
    requires_arch: str | None = Field(
        default=None,
        description="Required CPU architecture (e.g. 'arm64', 'x86_64')",
    )
    assigned_worker_id: str | None = Field(
        default=None, description="Worker node identifier currently assigned"
    )
    last_checkpoint_id: str | None = Field(
        default=None, description="Snapshot checkpoint identifier if checkpointable"
    )
    timeout_seconds: int | None = Field(
        default=None,
        ge=1,
        description="Optional per-job execution timeout in seconds",
    )
    deadline_at: datetime | None = Field(
        default=None,
        description="Optional UTC deadline timestamp for job execution",
    )
    status: JobStatus = Field(default_factory=JobStatus, description="Lifecycle status")
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    running_at: datetime | None = Field(
        default=None,
        description="Optional UTC timestamp when the job first entered RUNNING state",
    )
    completed_at: datetime | None = Field(
        default=None,
        description="Optional UTC timestamp when the job reached terminal DONE state",
    )
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    lifecycle_events: list[JobLifecycleEvent] = Field(
        default_factory=list,
        description="Ordered lifecycle state transition events for timeline rendering",
    )

    @property
    def state(self) -> JobState:
        """Convenience property for current job state."""
        return self.status.state

    @property
    def outcome(self) -> TerminalOutcome | None:
        """Convenience property for terminal outcome."""
        return self.status.outcome

    @model_validator(mode="after")
    def validate_invariants(self) -> Self:
        """Validate job invariants and synchronize user/owner defaults."""
        if not self.id.strip():
            msg = "Job id cannot be empty"
            raise ValueError(msg)
        if not self.command.strip():
            msg = "Job command cannot be empty"
            raise ValueError(msg)
        for seg in self.group_path:
            stripped = seg.strip()
            if not stripped or stripped in (".", "..") or "/" in seg or "\\" in seg:
                msg = (
                    f"Invalid group_path segment {seg!r}: segments must be non-empty "
                    "and cannot contain path separators or traversal tokens"
                )
                raise ValueError(msg)
        if self.owner == "default" and self.user != "default":
            object.__setattr__(self, "owner", self.user)
        elif self.owner == "default":
            for tag in self.tags:
                if tag.startswith("owner:"):
                    object.__setattr__(self, "owner", tag.split(":", 1)[1])
                    break
        if self.user == "default" and self.owner != "default":
            object.__setattr__(self, "user", self.owner)
        return self

    @property
    def has_timeout(self) -> bool:
        """Return True when an explicit execution timeout is configured."""
        return self.timeout_seconds is not None

    def with_recorded_lifecycle(self) -> Self:
        """Append the current ``(state, outcome, reason)`` if it differs from the last event.

        Returns:
            ``JobSpec`` with updated ``lifecycle_events`` (or ``self`` if unchanged).
        """
        last = self.lifecycle_events[-1] if self.lifecycle_events else None
        if (
            last is not None
            and last.state == self.status.state
            and last.outcome == self.status.outcome
            and last.reason == self.status.reason
            and last.worker_id == self.assigned_worker_id
        ):
            return self
        event = JobLifecycleEvent(
            state=self.status.state,
            outcome=self.status.outcome,
            reason=self.status.reason,
            worker_id=self.assigned_worker_id,
            timestamp=self.updated_at,
        )
        return self.model_copy(
            update={"lifecycle_events": [*self.lifecycle_events, event]}
        )


__all__ = [
    "JobLifecycleEvent",
    "JobSpec",
]
