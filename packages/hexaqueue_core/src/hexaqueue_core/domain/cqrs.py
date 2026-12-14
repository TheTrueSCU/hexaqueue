"""Unified CQRS command and query contracts.

Notes/Architectural Intent:
    Serves as the Single Source of Truth for all state transitions and queries
    across Hexaqueue interfaces (CLI, REST OpenAPI, gRPC Protobufs, and Web Dashboard).
    Every capability in Hexaqueue is modeled as an immutable Command or Query
    adhering to Hexagonal boundaries and the Principle of Least Privilege:
    callers execute under their natural identity, requiring explicit elevation
    (`elevate=True`) when mutating or inspecting cross-tenant resources.
"""

from datetime import UTC, datetime
from typing import Any, Self
from uuid import uuid4

from hexastack_core.domain import Command, Generic, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from hexaqueue_core.domain.collateral import CollateralKind, CollateralTier
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import TerminalOutcome
from hexaqueue_core.domain.node import ComputeNodeProfile
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationOwnershipScope,
    NotificationTrigger,
)
from hexaqueue_core.domain.retention import LogRetentionPolicy
from hexaqueue_core.domain.retry import DeadLetterRecord
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_core.domain.suite import SuiteSpec

_ALLOWED_JOB_KEYS: frozenset[str] = frozenset(
    {
        "args",
        "checkpointable",
        "collateral_ids",
        "command",
        "container",
        "created_at",
        "env",
        "group_path",
        "id",
        "name",
        "notifications",
        "priority",
        "priority_bonus",
        "resources",
        "run_id",
        "status",
        "tags",
        "updated_at",
        "user",
    }
)


def _normalize_run_spec(d: dict[str, Any]) -> tuple[RunSpec, str]:
    """Extract or construct RunSpec from raw workflow or job dictionary.

    Args:
        d: Mutable submission dictionary.

    Returns:
        Tuple of (constructed or extracted RunSpec, run_id string).
    """
    if "run_spec" not in d:
        run_id = str(d.pop("id", None) or f"run-{uuid4().hex[:8]}")
        run_name = str(
            d.pop("workflow_name", None) or d.pop("name", None) or "workflow_run"
        )
        d.pop("description", None)
        d.pop("version", None)
        d.pop("initial_inputs", None)
        spec = RunSpec(id=run_id, name=run_name, tags=d.pop("tags", ["workflow"]))
        return spec, run_id

    d.pop("workflow_name", None)
    d.pop("version", None)
    d.pop("initial_inputs", None)
    d.pop("description", None)
    spec_obj = d["run_spec"]
    if isinstance(spec_obj, RunSpec):
        return spec_obj, spec_obj.id
    if isinstance(spec_obj, dict):
        return spec_obj, str(spec_obj.get("id") or f"run-{uuid4().hex[:8]}")
    return spec_obj, f"run-{uuid4().hex[:8]}"


def _normalize_dependencies(raw_deps: Any) -> dict[str, list[str]]:
    """Convert parent/child dependency list into adjacency dictionary.

    Args:
        raw_deps: Raw dependencies mapping or list of edge objects.

    Returns:
        Child -> parents adjacency mapping dictionary.
    """
    if not isinstance(raw_deps, list):
        return raw_deps or {}
    norm_deps: dict[str, list[str]] = {}
    for item in raw_deps:
        if isinstance(item, dict):
            parent = item.get("parent")
            child = item.get("child")
            if child and parent:
                norm_deps.setdefault(str(child), []).append(str(parent))
    return norm_deps


def _normalize_jobs(raw_jobs: Any, run_id: str) -> list[Any]:
    """Ensure constituent jobs define required run_id and command fields.

    Args:
        raw_jobs: Constituent jobs list or collection.
        run_id: Root parent run identifier.

    Returns:
        Normalized list of job specification dicts or JobSpec instances.
    """
    if not isinstance(raw_jobs, list):
        return []
    norm_jobs: list[Any] = []
    for j in raw_jobs:
        if isinstance(j, dict):
            j_copy = dict(j)
            if "run_id" not in j_copy or not j_copy["run_id"]:
                j_copy["run_id"] = run_id
            if "command" not in j_copy or not j_copy["command"]:
                j_copy["command"] = f"run_step {j_copy.get('name', 'step')}"
            filtered_j = {k: v for k, v in j_copy.items() if k in _ALLOWED_JOB_KEYS}
            norm_jobs.append(filtered_j)
        else:
            norm_jobs.append(j)
    return norm_jobs


class SubmitRunCommand(Command):
    """Command to submit a directed acyclic graph (DAG) pipeline run.

    Args:
        run_spec: Root pipeline metadata and constraints.
        jobs: List of JobSpec definitions in this run.
        dependencies: Adjacency map of child_job_id -> list[parent_job_ids].
        user_id: Natural identity of submitting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    dependencies: dict[str, list[str]] = Field(
        default_factory=dict, description="Job dependency mapping"
    )
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    jobs: list[JobSpec] = Field(min_length=1, description="List of jobs in pipeline")
    run_spec: RunSpec = Field(description="Pipeline run specification")
    user_id: str = Field(default="default", description="Submitting user identity")

    @model_validator(mode="before")
    @classmethod
    def _normalize_workflow_or_spec(cls, data: Any) -> Any:
        """Normalize workflow submissions into structured SubmitRunCommand payloads."""
        if not isinstance(data, dict):
            return data

        d = dict(data)
        d["run_spec"], run_id = _normalize_run_spec(d)
        d["dependencies"] = _normalize_dependencies(d.get("dependencies"))
        d["jobs"] = _normalize_jobs(d.get("jobs"), run_id)
        return d


class SubmitSuiteCommand(Command):
    """Command to compile and submit a hierarchical suite workload.

    Args:
        suite_spec: Hierarchical suite specification with matrix expansions.
        user_id: Natural identity of submitting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    suite_spec: SuiteSpec = Field(description="Hierarchical suite specification")
    user_id: str = Field(default="default", description="Submitting user identity")


class CancelRunCommand(Command):
    """Command to cancel an active or pending pipeline run.

    Args:
        run_id: Pipeline run identifier.
        user_id: Natural identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    run_id: str = Field(description="Pipeline run identifier to cancel")
    user_id: str = Field(default="default", description="Requesting user identity")


class CancelGroupCommand(Command):
    """Command to cancel all non-terminal jobs within a run group prefix.

    Args:
        run_id: Pipeline run identifier.
        group_path: Hierarchical group path segments identifying the target subtree.
        user_id: Natural identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.

    Notes/Architectural Intent:
        Cancels intermediate group subtrees (such as a specific slice or stage
        within a package run) without terminating unrelated sibling groups.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    group_path: tuple[str, ...] = Field(
        min_length=1,
        description="Hierarchical group path prefix segments to cancel",
    )
    run_id: str = Field(description="Pipeline run identifier containing the group")
    user_id: str = Field(default="default", description="Requesting user identity")

    @model_validator(mode="after")
    def _validate_group_target(self) -> Self:
        """Validate run identifier and hierarchical group path segments."""
        if not self.run_id.strip():
            msg = "run_id cannot be empty"
            raise ValueError(msg)
        for seg in self.group_path:
            stripped = seg.strip()
            if not stripped or stripped in (".", "..") or "/" in seg or "\\" in seg:
                msg = (
                    f"Invalid group_path segment {seg!r}: segments must be non-empty "
                    "and cannot contain path separators or traversal tokens"
                )
                raise ValueError(msg)
        return self


class HoldJobCommand(Command):
    """Command to place an administrative hold on a job.

    Args:
        job_id: Unique job identifier.
        user_id: Natural identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    job_id: str = Field(description="Job identifier to hold")
    user_id: str = Field(default="default", description="Requesting user identity")


class ReleaseJobCommand(Command):
    """Command to release an administrative hold on a job.

    Args:
        job_id: Unique job identifier.
        user_id: Natural identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    job_id: str = Field(description="Job identifier to release")
    user_id: str = Field(default="default", description="Requesting user identity")


class CancelJobCommand(Command):
    """Command to terminate an individual job.

    Args:
        job_id: Unique job identifier.
        cascade: Also cancel transitive downstream DAG dependents.
        user_id: Natural identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cascade: bool = Field(
        default=False, description="Also cancel transitive downstream DAG dependents"
    )
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    job_id: str = Field(description="Job identifier to cancel")
    user_id: str = Field(default="default", description="Requesting user identity")


class RegisterCollateralCommand(Command):
    """Command to register and stage collateral assets for job execution.

    Args:
        name: Logical name of the collateral asset.
        version: Semantic or content version tag.
        checksum_sha256: Cryptographic SHA256 digest of payload.
        size_bytes: Payload length in bytes.
        tier: Retention and distribution tier.
        kind: Kind/type of collateral asset.
        target_path: Container destination path.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    checksum_sha256: str = Field(description="Expected SHA256 hex digest")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    kind: CollateralKind = Field(
        default=CollateralKind.BUNDLE, description="Collateral artifact kind"
    )
    name: str = Field(description="Collateral asset name")
    size_bytes: int = Field(gt=0, description="Payload size in bytes")
    target_path: str = Field(default="", description="Target destination path")
    tier: CollateralTier = Field(
        default=CollateralTier.TEMPORARY, description="Collateral retention tier"
    )
    ttl_seconds: int | None = Field(
        default=None,
        ge=1,
        description="Optional custom time-to-live in seconds for TEMPORARY collateral",
    )
    user_id: str = Field(default="default", description="Submitting user identity")
    version: str = Field(default="latest", description="Version string")


class PinCollateralCommand(Command):
    """Command to declare active execution pinning on a collateral bundle.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class UnpinCollateralCommand(Command):
    """Command to release active execution pinning on a collateral bundle.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class EvictExpiredCollateralCommand(Command):
    """Command to trigger garbage collection eviction of expired temporary collateral.

    Args:
        max_age_seconds: Optional default TTL in seconds since last access.
        high_watermark_bytes: Optional storage capacity threshold in bytes.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    high_watermark_bytes: int | None = Field(
        default=None,
        ge=1,
        description="Optional storage budget high watermark in bytes",
    )
    max_age_seconds: int | None = Field(
        default=None, ge=1, description="Optional maximum age in seconds"
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class GetCollateralBundleQuery(Query):
    """Query to retrieve metadata for a collateral bundle.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Requesting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class ListCollateralQuery(Query):
    """Query to list collateral bundles visible to the requesting identity.

    Args:
        user_id: Requesting user identity.
        elevate: Explicit administrative privilege elevation flag.

    Notes/Architectural Intent:
        Non-elevated callers receive only bundles where ``owner == user_id``.
        Elevated administrators receive all bundles across owners.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class PromoteCollateralCommand(Command):
    """Command to promote TEMPORARY collateral to PERMANENT retention tier.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.

    Notes/Architectural Intent:
        Exempts golden images and critical datasets from LRU/TTL garbage
        collection eviction. Requires administrative elevation.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class DeleteCollateralCommand(Command):
    """Command to delete an unused collateral bundle from CAS storage.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.

    Notes/Architectural Intent:
        Deletion is strictly guarded when the bundle is pinned or referenced by
        any non-terminal job's ``collateral_ids``. Non-admin users may only
        delete their own unused TEMPORARY bundles.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class PurgeUnusedCollateralResult(BaseModel):
    """Structured result returned by ``PurgeUnusedCollateralCommand``.

    Args:
        deleted_ids: Collateral bundle IDs purged (or eligible if ``dry_run=True``).
        deleted_count: Number of purged (or eligible) bundles.
        reclaimed_bytes: Total CAS payload bytes reclaimed (or reclaimable).
        skipped_in_use_count: Count of temporary bundles skipped because they are pinned or referenced by non-terminal jobs.
        dry_run: Whether the operation was executed as a non-destructive preview.

    Notes/Architectural Intent:
        Provides an auditable summary for both dry-run previews in the Dashboard/CLI
        and actual CAS cleanup operations.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    deleted_count: int = Field(
        default=0, ge=0, description="Number of purged or eligible bundles"
    )
    deleted_ids: list[str] = Field(
        default_factory=list, description="Purged or eligible bundle identifiers"
    )
    dry_run: bool = Field(default=False, description="Dry-run preview flag")
    reclaimed_bytes: int = Field(
        default=0, ge=0, description="Total reclaimed or reclaimable bytes"
    )
    skipped_in_use_count: int = Field(
        default=0,
        ge=0,
        description="Count of temporary bundles skipped due to pins or active jobs",
    )


class PurgeUnusedCollateralCommand(Command):
    """Command to purge unused TEMPORARY collateral bundles without waiting for TTL expiry.

    Args:
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.
        all_owners: When True, purge across all owners (requires ``elevate=True``).
        target_user_id: Optional specific owner to purge (requires ``elevate=True``
            when ``target_user_id != user_id``).
        dry_run: When True, compute eligible bundles and bytes without deleting.

    Notes/Architectural Intent:
        Supports three scopes: mine (default), specific user (``target_user_id``),
        and all owners (``all_owners=True``). Never deletes ``CollateralTier.PERMANENT``
        bundles, pinned bundles (``active_pin_count > 0``), or bundles referenced by
        any non-terminal job.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    all_owners: bool = Field(
        default=False,
        description="Purge unused temporary bundles across all owners (admin only)",
    )
    dry_run: bool = Field(
        default=False, description="Preview eligible bundles without deleting"
    )
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    target_user_id: str | None = Field(
        default=None,
        description="Optional target owner whose unused temporary bundles to purge",
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class FindCollateralByChecksumQuery(Query):
    """Query to look up an approved collateral bundle by SHA-256 CAS digest.

    Args:
        sha256_checksum: Hexadecimal 64-character SHA-256 digest.
        user_id: Requesting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    sha256_checksum: str = Field(
        min_length=64, max_length=64, description="Hexadecimal SHA-256 checksum digest"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class GetCollateralDownloadUrlQuery(Query):
    """Query to vend a presigned or direct download URL for approved collateral.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Requesting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class CreatePtySessionCommand(Command):
    """Command to request an interactive pseudo-terminal session inside a running job.

    Args:
        job_id: Target job identifier.
        session_id: Unique interactive session identifier.
        command: Command vector to execute in PTY.
        user_id: Identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
        rows: Initial terminal rows.
        cols: Initial terminal columns.
        term_type: Emulated terminal capability string.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cols: int = Field(default=80, ge=1, le=1000, description="Terminal columns")
    command: list[str] = Field(
        default_factory=lambda: ["/bin/bash"],
        description="Command vector to spawn",
    )
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    job_id: str = Field(default="", description="Target running job identifier")
    rows: int = Field(default=24, ge=1, le=1000, description="Terminal rows")
    session_id: str = Field(
        default="", description="Unique interactive session identifier"
    )
    term_type: str = Field(
        default="xterm-256color", description="TERM environment string"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class CreateBastionSessionCommand(Command):
    """Command to launch a secure bastion shell session on a worker compute node.

    Args:
        node_id: Identifier of target compute node.
        session_id: Unique interactive session identifier.
        user_id: Identity of requesting operator.
        elevate: Explicit administrative privilege elevation flag.
        rows: Initial terminal rows.
        cols: Initial terminal columns.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cols: int = Field(default=80, ge=1, le=1000, description="Terminal columns")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    node_id: str = Field(description="Target compute worker node identifier")
    rows: int = Field(default=24, ge=1, le=1000, description="Terminal rows")
    session_id: str = Field(description="Unique interactive session identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


class SettleBudgetCommand(Command):
    """Command to settle consumption against project budget ledger.

    Args:
        project_id: Project identifier.
        amount_cents: Budget consumption amount in micro-units/cents.
        user_id: Identity of actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    actual_credits: float = Field(
        default=0.0, ge=0.0, description="Actual HQ credits consumed"
    )
    amount_cents: int = Field(default=0, ge=0, description="Settled consumption amount")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    project_id: str = Field(default="", description="Project identifier")
    reservation_id: str = Field(default="", description="Reservation hold token ID")
    user_id: str = Field(default="default", description="Requesting user identity")


class ReserveBudgetCommand(Command):
    """Command to place a pre-emptive budget hold for job execution.

    Args:
        tenant_id: Target tenant account identifier.
        job_id: Target job identifier.
        estimated_credits: Maximum credits to hold.
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    estimated_credits: float = Field(
        ge=0.0, description="Estimated maximum credits to hold"
    )
    job_id: str = Field(description="Job identifier")
    tenant_id: str = Field(description="Tenant or project account identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


class SettleSegmentCommand(Command):
    """Command to settle an incremental execution segment upon preemption.

    Args:
        reservation_id: Target reservation hold identifier.
        segment_credits: Credits consumed during this execution segment.
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    reservation_id: str = Field(description="Target reservation hold identifier")
    segment_credits: float = Field(
        ge=0.0, description="Credits consumed during this execution segment"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class ReleaseBudgetCommand(Command):
    """Command to release an active budget hold in full without billing.

    Args:
        reservation_id: Target reservation hold identifier.
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    reservation_id: str = Field(description="Target reservation hold identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


class GetTenantBalanceQuery(Query):
    """Query to retrieve tenant credit balance and active hold details.

    Args:
        tenant_id: Target tenant account identifier.
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    tenant_id: str = Field(description="Tenant account identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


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


class GetLogsQuery(Query):
    """Query to retrieve historical execution logs for a job.

    Args:
        job_id: Unique job identifier.
        tail: Optional count of trailing lines/chunks to fetch.
        user_id: Identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    job_id: str = Field(description="Job identifier")
    tail: int | None = Field(default=None, ge=1, description="Tail chunk count")
    user_id: str = Field(default="default", description="Requesting user identity")


class StreamLogsQuery(Query):
    """Query to stream execution logs in real-time.

    Args:
        job_id: Unique job identifier.
        follow: Whether to hold connection open for live logs.
        tail: Optional historical lines count.
        user_id: Identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    follow: bool = Field(default=False, description="Live follow streaming flag")
    job_id: str = Field(description="Job identifier")
    tail: int | None = Field(default=None, ge=1, description="Tail chunk count")
    user_id: str = Field(default="default", description="Requesting user identity")


class RequestLogUploadUrlCommand(Command):
    """Command from worker to request a presigned write URL for job logs.

    Args:
        job_id: Unique job identifier.
        outcome: TerminalOutcome of the job execution.
        size_bytes: Estimated size in bytes of compressed log payload.
        expires_in_seconds: Expiration TTL for presigned upload URL.
        user_id: Identity of submitting worker or user.
        elevate: Explicit administrative elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    expires_in_seconds: int = Field(
        default=300, ge=30, le=3600, description="Upload URL expiration TTL"
    )
    job_id: str = Field(description="Job identifier")
    outcome: TerminalOutcome = Field(description="Terminal execution outcome")
    size_bytes: int = Field(default=0, ge=0, description="Estimated log payload bytes")
    user_id: str = Field(default="default", description="Requesting user identity")


class PresignedUploadToken(BaseModel):
    """Presigned upload token and retention metadata returned to worker.

    Args:
        job_id: Unique job identifier.
        upload_url: Preauthenticated write endpoint (e.g. S3 PUT URL).
        storage_key: Cloud object storage destination key.
        retention_policy: Differential retention policy and tags applied.
        expires_in_seconds: Validity TTL for presigned upload link.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    expires_in_seconds: int = Field(description="Upload URL validity in seconds")
    job_id: str = Field(description="Job identifier")
    retention_policy: LogRetentionPolicy = Field(
        description="Applied differential retention policy"
    )
    storage_key: str = Field(description="Cloud storage object key")
    upload_url: str = Field(description="Direct presigned PUT endpoint")


class NotifyLogUploadCompleteCommand(Command):
    """Command notifying the server that worker finished uploading log payload.

    Args:
        job_id: Unique job identifier.
        storage_key: Cloud object storage key where logs were stored.
        sha256_checksum: Optional SHA-256 digest of uploaded log payload.
        size_bytes: Actual size in bytes of uploaded log payload.
        user_id: Identity of submitting worker or user.
        elevate: Explicit administrative elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    job_id: str = Field(description="Job identifier")
    sha256_checksum: str | None = Field(
        default=None, description="Hexadecimal SHA-256 digest"
    )
    size_bytes: int = Field(default=0, ge=0, description="Payload size in bytes")
    storage_key: str = Field(description="Cloud storage destination key")
    user_id: str = Field(default="default", description="Requesting user identity")


class GetJobLogDownloadUrlQuery(Query):
    """Query to resolve a direct presigned read URL for client log streaming.

    Args:
        job_id: Unique job identifier.
        expires_in_seconds: Download URL expiration TTL in seconds.
        user_id: Identity of requesting user.
        elevate: Explicit administrative elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    expires_in_seconds: int = Field(
        default=900, ge=30, le=86400, description="Download URL expiration TTL"
    )
    job_id: str = Field(description="Job identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


class PresignedDownloadUrl(BaseModel):
    """Preauthenticated download URL descriptor returned to client.

    Args:
        job_id: Unique job identifier.
        download_url: Preauthenticated direct read URL (e.g. S3 GET URL).
        storage_key: Cloud object storage destination key.
        expires_in_seconds: Validity TTL for presigned download link.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    download_url: str = Field(description="Direct presigned GET endpoint")
    expires_in_seconds: int = Field(description="Download URL validity in seconds")
    job_id: str = Field(description="Job identifier")
    storage_key: str = Field(description="Cloud storage object key")


class RewindRunCommand(Command):
    """Command to rewind a DAG run and re-execute failed/targeted tasks and downstream dependents.

    Args:
        run_id: Pipeline run identifier.
        target_job_ids: List of job IDs to rewind and re-execute.
        user_id: Natural identity of requesting user.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(description="Pipeline run identifier to rewind")
    target_job_ids: list[str] = Field(description="Target seed jobs to rewind")
    user_id: str = Field(default="default", description="Requesting user identity")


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


class BudgetReportResponse(BaseModel):
    """Aggregated budget and burn rate analytics report.

    Args:
        window_hours: Rolling historical window in hours.
        total_spend_credits: Total settled HQ Credits across window.
        burn_rate_credits_per_hour: Average credits consumed per hour.
        total_reservations: Number of budget reservation records evaluated.
        by_tenant: Breakdown of spend by tenant or project account.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    burn_rate_credits_per_hour: float = Field(
        default=0.0, description="Average burn rate in credits per hour"
    )
    by_tenant: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Per-tenant aggregated spend and resource breakdown",
    )
    total_reservations: int = Field(
        default=0, description="Total reservation events processed"
    )
    total_spend_credits: float = Field(
        default=0.0, description="Total settled credits in time window"
    )
    window_hours: int = Field(description="Rolling time window in hours")


class GetBudgetReportQuery(Query):
    """Query to compute zero-copy columnar budget and spend projections.

    Args:
        tenant_id: Optional tenant or project filter.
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
    tenant_id: str | None = Field(
        default=None, description="Optional tenant account filter"
    )
    user_id: str = Field(default="default", description="Requesting user identity")
    window_hours: int = Field(
        default=24, ge=1, description="Rolling time window in hours"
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


class GetNotificationSettingsQuery(Query):
    """Query to retrieve effective category-routed notification settings (secrets masked)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(default=False, description="Administrative elevation flag")
    user_id: str = Field(default="default", description="Requesting user identity")


class GetUserNotificationPreferencesQuery(Query):
    """Query to retrieve a user's personal notification filter preferences (secrets masked)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(default=False, description="Administrative elevation flag")
    user_id: str = Field(default="default", description="Target user identity")


class GetCollateralGcConfigQuery(Query):
    """Query to retrieve effective CAS collateral GC settings and drift metadata."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(default=False, description="Administrative elevation flag")
    user_id: str = Field(default="default", description="Requesting user identity")


class UpdateCollateralGcConfigCommand(Command):
    """Command to update and persist CAS collateral GC configuration (admin only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clear_high_watermark: bool = Field(
        default=False, description="Clear high_watermark_bytes back to None"
    )
    clear_max_age: bool = Field(
        default=False, description="Clear max_age_seconds back to None"
    )
    elevate: bool = Field(default=False, description="Administrative elevation flag")
    enabled: bool | None = Field(
        default=None, description="Enable or disable background CollateralGcRunner"
    )
    high_watermark_bytes: int | None = Field(
        default=None, ge=1, description="Optional storage ceiling in bytes"
    )
    interval_seconds: float | None = Field(
        default=None, gt=0.0, description="Sweep interval in seconds"
    )
    max_age_seconds: int | None = Field(
        default=None, ge=1, description="Default temporary bundle TTL in seconds"
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class UpdateNotificationSettingsCommand(Command):
    """Command to update and persist category-routed Apprise notification settings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    budget: list[str] = Field(default_factory=list, description="Budget alert URLs")
    cooldown_seconds: float = Field(
        default=300.0, ge=0.0, description="Deduplication cooldown in seconds"
    )
    elevate: bool = Field(default=False, description="Administrative elevation flag")
    job_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.NONE,
        description="Default lifecycle triggers for runs_default job-level alerts",
    )
    ops_critical: list[str] = Field(
        default_factory=list, description="Critical ops alert URLs"
    )
    ops_info: list[str] = Field(
        default_factory=list, description="Informational ops alert URLs"
    )
    ops_info_enabled: bool = Field(
        default=True, description="Whether ops_info alerts are dispatched"
    )
    run_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.ERRORS,
        description="Default lifecycle triggers for runs_default run-level alerts",
    )
    runs_default: list[str] = Field(
        default_factory=list, description="Default run/job fallback URLs"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class UpdateUserNotificationPreferencesCommand(Command):
    """Command to update and persist a user's personal notification filter preferences."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(default=False, description="Administrative elevation flag")
    enabled: bool = Field(default=True, description="Enable personal notifications")
    job_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.NONE,
        description="Bitwise lifecycle triggers for job-level alerts",
    )
    owner_ids: list[str] = Field(
        default_factory=list,
        description="Explicit owner IDs to follow in addition to user_id",
    )
    ownership_scope: NotificationOwnershipScope = Field(
        default=NotificationOwnershipScope.MINE,
        description="Ownership scope filter (mine, project, all)",
    )
    project_ids: list[str] = Field(
        default_factory=list,
        description="Project IDs matched when ownership_scope is 'project'",
    )
    run_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.TERMINAL,
        description="Bitwise lifecycle triggers for run-level alerts",
    )
    targets: list[str] = Field(
        default_factory=list,
        description="Personal Apprise destination URIs",
    )
    user_id: str = Field(default="default", description="Target user identity")


class SendTestNotificationCommand(Command):
    """Command to dispatch a synthetic test notification to a configured category."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: NotificationAlertCategory = Field(
        default=NotificationAlertCategory.OPS_CRITICAL,
        description="Target routing category to test",
    )
    elevate: bool = Field(default=False, description="Administrative elevation flag")
    message: str | None = Field(
        default=None, description="Optional custom test message body"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


__all__ = [
    "BudgetReportResponse",
    "CancelGroupCommand",
    "CancelJobCommand",
    "CancelRunCommand",
    "ClusterMetricsReport",
    "ClusterStatsReport",
    "CreateBastionSessionCommand",
    "CreatePtySessionCommand",
    "DeadLetterQueueReport",
    "DeleteCollateralCommand",
    "EvictExpiredCollateralCommand",
    "ExplainJobQuery",
    "FindCollateralByChecksumQuery",
    "GetBudgetReportQuery",
    "GetClusterHealthQuery",
    "GetClusterMetricsQuery",
    "GetClusterScalingQuery",
    "GetCollateralBundleQuery",
    "GetCollateralDownloadUrlQuery",
    "GetCollateralGcConfigQuery",
    "GetDeadLetterQueueQuery",
    "GetFairShareTreeQuery",
    "GetJobLogDownloadUrlQuery",
    "GetJobQuery",
    "GetLogsQuery",
    "GetNodesQuery",
    "GetNotificationSettingsQuery",
    "GetQueueStatsQuery",
    "GetRunStatusQuery",
    "GetTenantBalanceQuery",
    "GetUserNotificationPreferencesQuery",
    "HeartbeatNodeCommand",
    "HoldJobCommand",
    "ListCollateralQuery",
    "ListComputeNodesQuery",
    "ListJobsQuery",
    "ListRunsQuery",
    "NodesReport",
    "NotifyLogUploadCompleteCommand",
    "PinCollateralCommand",
    "PresignedDownloadUrl",
    "PresignedUploadToken",
    "PromoteCollateralCommand",
    "PurgeUnusedCollateralCommand",
    "PurgeUnusedCollateralResult",
    "ReconcileCapacityCommand",
    "RegisterCollateralCommand",
    "RegisterNodeCommand",
    "ReleaseBudgetCommand",
    "ReleaseJobCommand",
    "RequestLogUploadUrlCommand",
    "ReserveBudgetCommand",
    "RewindRunCommand",
    "SendTestNotificationCommand",
    "SetClusterIntakeCommand",
    "SettleBudgetCommand",
    "SettleSegmentCommand",
    "SimulatePlacementQuery",
    "StreamLogsQuery",
    "SubmitRunCommand",
    "SubmitSuiteCommand",
    "UnpinCollateralCommand",
    "UpdateCollateralGcConfigCommand",
    "UpdateNotificationSettingsCommand",
    "UpdateUserNotificationPreferencesCommand",
]
