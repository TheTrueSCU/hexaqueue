"""Suite, task, context, and compilation result domain models."""

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hexaqueue_core.domain.dag import DependencySpec, JobDagEngine
from hexaqueue_core.domain.group import ResourceOverrideSpec
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.notification import NotificationPolicy
from hexaqueue_core.domain.resources import ResourceRequirements


def _merge_resource_overrides(
    base: ResourceRequirements,
    override: ResourceRequirements | ResourceOverrideSpec | None,
) -> ResourceRequirements:
    """Merge resource requirements or overrides on top of a base ResourceRequirements.

    Args:
        base: Base resource requirements to inherit from.
        override: Specific ResourceRequirements or ResourceOverrideSpec, or None.

    Returns:
        Merged ResourceRequirements instance.
    """
    if override is None:
        return base
    if isinstance(override, ResourceOverrideSpec):
        return override.apply_to(base)
    return override


class TaskSpec(BaseModel):
    """Specification of a concrete leaf task or test in a hierarchical suite.

    Args:
        id: Unique task identifier or parameterized template (e.g. 'test_inference_${batch_size}').
        name: Optional human-readable task name template.
        command: Executable command string or template (e.g. 'pytest tests/ -k ${filter}').
        args: List of command-line arguments or templates.
        env: Dictionary of task-specific environment variables.
        resources: Compute and hardware requirements or overrides.
        tags: Affinity, placement, and categorization tags.
        collateral_ids: Associated collateral bundle IDs required by this task.
        matrix: Cartesian product matrix mapping variable name to sequence of values.
        variables: Key-value dictionary of local parameters for interpolation.
        depends_on: List of upstream task or suite IDs this task depends on.
        priority: Base priority level override.
        user: User identifier override.
        checkpointable: Whether task can be safely checkpointed upon preemption.
        notifications: Notification policies for lifecycle events.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    __test__ = False

    id: str = Field(description="Unique task identifier template")
    name: str | None = Field(
        default=None, description="Human-readable task name template"
    )
    command: str = Field(description="Executable command string or template")
    args: list[str] = Field(default_factory=list, description="Command-line arguments")
    env: dict[str, str] = Field(
        default_factory=dict, description="Task-specific environment variables"
    )
    resources: ResourceRequirements | ResourceOverrideSpec | None = Field(
        default=None, description="Resource requirements or partial overrides"
    )
    tags: list[str] = Field(default_factory=list, description="Task tags")
    collateral_ids: list[str] = Field(
        default_factory=list, description="Associated collateral bundle IDs"
    )
    matrix: dict[str, list[object]] = Field(
        default_factory=dict,
        description="Combinatorial parameter matrix sweep for this task",
    )
    variables: dict[str, object] = Field(
        default_factory=dict, description="Template variables for interpolation"
    )
    depends_on: list[str] = Field(
        default_factory=list, description="Upstream prerequisite task or suite IDs"
    )
    priority: int | None = Field(
        default=None, description="Optional priority level override"
    )
    user: str | None = Field(
        default=None, description="Optional user identifier override"
    )
    checkpointable: bool | None = Field(
        default=None, description="Optional checkpointable override"
    )
    notifications: list[NotificationPolicy] = Field(
        default_factory=list, description="Lifecycle event notification policies"
    )

    @model_validator(mode="after")
    def validate_invariants(self) -> Self:
        """Validate task invariants."""
        if not self.id.strip():
            msg = "Task 'id' cannot be empty"
            raise ValueError(msg)
        if not self.command.strip():
            msg = "Task 'command' cannot be empty"
            raise ValueError(msg)
        return self


# TestSpec is an alias for TaskSpec to provide seamless test suite terminology.
TestSpec = TaskSpec


class SuiteContext(BaseModel):
    """Cascading context specification inherited by descendant child suites and leaf tasks.

    Args:
        env: Inherited environment variables.
        resources: Inherited resource requirements or overrides.
        args: Inherited command-line arguments (prepended to child arguments).
        tags: Inherited metadata and placement tags.
        collateral_ids: Inherited collateral bundle IDs.
        variables: Inherited template variables for interpolation.
        priority: Inherited base priority.
        user: Inherited user or team account identifier.
        checkpointable: Inherited checkpointable flag.
        depends_on: Inherited dependencies applied to all constituent tasks.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    env: dict[str, str] = Field(
        default_factory=dict, description="Inherited environment variables"
    )
    resources: ResourceRequirements | ResourceOverrideSpec | None = Field(
        default=None, description="Inherited resource defaults"
    )
    args: list[str] = Field(
        default_factory=list, description="Inherited command-line flags/arguments"
    )
    tags: list[str] = Field(default_factory=list, description="Inherited tags")
    collateral_ids: list[str] = Field(
        default_factory=list, description="Inherited collateral bundle IDs"
    )
    variables: dict[str, object] = Field(
        default_factory=dict, description="Inherited template variables"
    )
    priority: int | None = Field(
        default=None, description="Inherited base priority level"
    )
    user: str | None = Field(default=None, description="Inherited user identifier")
    checkpointable: bool | None = Field(
        default=None, description="Inherited checkpointable capability"
    )
    depends_on: list[str] = Field(
        default_factory=list, description="Inherited dependencies"
    )


class SuiteSpec(BaseModel):
    """Hierarchical workload bundle containing nested child suites and leaf tasks.

    Args:
        id: Unique suite identifier.
        name: Optional human-readable suite title.
        context: Optional explicit SuiteContext bundle.
        env: Direct environment variables (merged with context).
        resources: Direct resource defaults (merged with context).
        args: Direct command-line arguments (merged with context).
        tags: Direct categorization tags (merged with context).
        collateral_ids: Direct collateral dependencies (merged with context).
        variables: Direct template variables (merged with context).
        priority: Direct priority setting.
        user: Direct user setting.
        checkpointable: Direct checkpointable setting.
        matrix: Cartesian product parameter sweep for this suite branch.
        suites: Sequence of nested child SuiteSpec instances.
        tasks: Sequence of leaf TaskSpec instances.
        tests: Optional alias for tasks; merged with tasks.
        depends_on: Upstream suite or task dependencies required before this suite executes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(description="Unique suite identifier")
    name: str | None = Field(default=None, description="Human-readable suite title")
    context: SuiteContext | None = Field(
        default=None, description="Cascading suite context"
    )
    env: dict[str, str] = Field(
        default_factory=dict, description="Suite-scoped environment variables"
    )
    resources: ResourceRequirements | ResourceOverrideSpec | None = Field(
        default=None, description="Suite-scoped resource defaults"
    )
    args: list[str] = Field(
        default_factory=list, description="Suite-scoped command arguments"
    )
    tags: list[str] = Field(default_factory=list, description="Suite-scoped tags")
    collateral_ids: list[str] = Field(
        default_factory=list, description="Suite-scoped collateral bundle IDs"
    )
    variables: dict[str, object] = Field(
        default_factory=dict, description="Suite-scoped template variables"
    )
    priority: int | None = Field(
        default=None, description="Suite-scoped priority default"
    )
    user: str | None = Field(default=None, description="Suite-scoped user default")
    checkpointable: bool | None = Field(
        default=None, description="Suite-scoped checkpointable default"
    )
    matrix: dict[str, list[object]] = Field(
        default_factory=dict,
        description="Combinatorial parameter matrix sweep for this suite branch",
    )
    suites: list["SuiteSpec"] = Field(
        default_factory=list, description="Nested child suites"
    )
    tasks: list[TaskSpec] = Field(
        default_factory=list, description="Leaf task specifications"
    )
    tests: list[TaskSpec] = Field(
        default_factory=list, description="Alias/synonym for leaf task specifications"
    )
    depends_on: list[str] = Field(
        default_factory=list, description="Dependencies required for entire suite"
    )

    @model_validator(mode="after")
    def validate_invariants(self) -> Self:
        """Validate suite invariants and reconcile tasks with tests."""
        if not self.id.strip():
            msg = "Suite 'id' cannot be empty"
            raise ValueError(msg)
        if self.tests and not self.tasks:
            object.__setattr__(self, "tasks", list(self.tests))
        elif self.tests and self.tasks:
            object.__setattr__(self, "tasks", list(self.tasks) + list(self.tests))
        return self


class ResolvedContext(BaseModel):
    """Immutable resolved snapshot of inherited parameters at a specific tree node.

    Args:
        env: Merged environment variables.
        resources: Fully resolved compute resource requirements.
        args: Prepended/merged command arguments.
        tags: Deduplicated union of affinity tags.
        collateral_ids: Deduplicated union of collateral bundle IDs.
        variables: Merged template variables.
        priority: Effective job priority.
        user: Effective user identifier.
        checkpointable: Effective checkpointable flag.
        depends_on: List of upstream prerequisite IDs.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    env: dict[str, str] = Field(default_factory=dict)
    resources: ResourceRequirements = Field(default_factory=ResourceRequirements)
    args: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    collateral_ids: list[str] = Field(default_factory=list)
    variables: dict[str, object] = Field(default_factory=dict)
    priority: int = Field(default=100)
    user: str = Field(default="default")
    checkpointable: bool = Field(default=False)
    depends_on: list[str] = Field(default_factory=list)


class SuiteCompilationResult(BaseModel):
    """Compilation output comprising flattened JobSpecs and resolved DAG dependencies.

    Args:
        jobs: List of flattened, concrete JobSpec entities ready for dispatch.
        dependencies: Adjacency map of child job ID -> list of DependencySpec prerequisites.
        suite_task_map: Mapping from suite ID -> list of constituent leaf job IDs.
        dag: Validated JobDagEngine instance representing execution dependencies.
    """

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    jobs: list[JobSpec] = Field(description="Flattened list of concrete jobs")
    dependencies: dict[str, list[DependencySpec]] = Field(
        default_factory=dict, description="Job-to-job dependency mappings"
    )
    suite_task_map: dict[str, list[str]] = Field(
        default_factory=dict, description="Mapping of suite ID to leaf job IDs"
    )
    dag: JobDagEngine = Field(description="Topologically validated DAG engine")

    @property
    def job_count(self) -> int:
        """Total number of compiled leaf jobs."""
        return len(self.jobs)

    def get_job(self, job_id: str) -> JobSpec | None:
        """Retrieve a compiled job by its unique identifier.

        Args:
            job_id: Unique job identifier.

        Returns:
            Matching JobSpec, or None if not found.
        """
        for job in self.jobs:
            if job.id == job_id:
                return job
        return None

    def topological_order(self) -> list[str]:
        """Compute the deterministic topological execution order of compiled jobs.

        Returns:
            List of job IDs ordered from prerequisites to dependents.
        """
        all_ids = {j.id for j in self.jobs}
        return self.dag.validate_and_topological_sort(all_ids)
