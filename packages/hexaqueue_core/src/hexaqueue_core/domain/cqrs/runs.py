"""Run, suite, and job lifecycle CQRS contracts."""

from typing import Self
from uuid import uuid4

from hexastack_core.domain import Command
from pydantic import ConfigDict, Field, model_validator

from hexaqueue_core.domain.job import JobSpec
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


def _normalize_run_spec(d: dict[str, object]) -> tuple[RunSpec, str]:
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
        raw_tags = d.pop("tags", ["workflow"])
        tags = (
            [str(t) for t in raw_tags] if isinstance(raw_tags, list) else ["workflow"]
        )
        spec = RunSpec(id=run_id, name=run_name, tags=tags)
        return spec, run_id

    d.pop("workflow_name", None)
    d.pop("version", None)
    d.pop("initial_inputs", None)
    d.pop("description", None)
    spec_obj = d["run_spec"]
    if isinstance(spec_obj, RunSpec):
        return spec_obj, spec_obj.id
    if isinstance(spec_obj, dict):
        parsed = RunSpec.model_validate(spec_obj)
        return parsed, parsed.id
    return RunSpec.model_validate(spec_obj), f"run-{uuid4().hex[:8]}"


def _normalize_dependencies(raw_deps: object) -> dict[str, list[str]]:
    """Convert parent/child dependency list into adjacency dictionary.

    Args:
        raw_deps: Raw dependencies mapping or list of edge objects.

    Returns:
        Child -> parents adjacency mapping dictionary.
    """
    if not isinstance(raw_deps, list):
        if isinstance(raw_deps, dict):
            return {
                str(k): [str(p) for p in v] if isinstance(v, list) else []
                for k, v in raw_deps.items()
            }
        return {}
    norm_deps: dict[str, list[str]] = {}
    for item in raw_deps:
        if isinstance(item, dict):
            parent = item.get("parent")
            child = item.get("child")
            if child and parent:
                norm_deps.setdefault(str(child), []).append(str(parent))
    return norm_deps


def _normalize_jobs(raw_jobs: object, run_id: str) -> list[object]:
    """Ensure constituent jobs define required run_id and command fields.

    Args:
        raw_jobs: Constituent jobs list or collection.
        run_id: Root parent run identifier.

    Returns:
        Normalized list of job specification dicts or JobSpec instances.
    """
    if not isinstance(raw_jobs, list):
        return []
    norm_jobs: list[object] = []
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
    def _normalize_workflow_or_spec(cls, data: object) -> object:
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


class RerunJobCommand(Command):
    """Command to re-enqueue an individual terminal or blocked job.

    Args:
        job_id: Unique job identifier to rerun.
        user_id: Natural identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.

    Notes/Architectural Intent:
        Clones the original JobSpec while resetting execution state and
        incrementing ``retry_count`` so failed or cancelled jobs can be
        retried without resubmitting the entire pipeline.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    job_id: str = Field(description="Job identifier to rerun")
    user_id: str = Field(default="default", description="Requesting user identity")


class RerunRunCommand(Command):
    """Command to re-enqueue jobs within an existing pipeline run.

    Args:
        run_id: Pipeline run identifier to rerun.
        failed_only: When True, rerun only failed/timed-out/cancelled/blocked jobs.
        user_id: Natural identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.

    Notes/Architectural Intent:
        Preserves run identity and DAG dependencies while resetting targeted
        jobs so aggregate run status and GitHub callbacks are re-evaluated
        once retried jobs complete.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    failed_only: bool = Field(
        default=False,
        description="Only re-enqueue failed, timed-out, cancelled, or blocked jobs",
    )
    run_id: str = Field(description="Pipeline run identifier to rerun")
    user_id: str = Field(default="default", description="Requesting user identity")
