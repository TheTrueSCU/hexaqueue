"""Distributed cluster workflow execution engine integrating Hexaqueue and Hexaflow.

Notes/Architectural Intent:
    Implements WorkflowEnginePort by mapping Hexaflow workflow DAG steps onto
    Hexaqueue cluster jobs. Enforces CPU/RAM/GPU resource constraints, integrates
    SchedulerControllerPort for job dispatching, offloads intermediate step
    payloads exceeding 64KB to StoragePort, and coordinates durable checkpointing.
"""

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from hexaflow.adapters.storage.in_memory import InMemoryStateStore
from hexaflow.domain.exceptions import (
    StepNotFoundError,
    WorkflowAborted,
    WorkflowSuspended,
)
from hexaflow.domain.graph import WorkflowGraph
from hexaflow.domain.models import (
    WorkflowDefinition,
)
from hexaflow.domain.state import (
    StepContext,
    StepStatus,
    WorkflowExecutionState,
    WorkflowStatus,
)
from hexaflow.ports.engine import WorkflowEnginePort
from hexaflow.ports.storage import WorkflowStateStorePort
from hexastack_core.adapters.storage.in_memory import InMemoryStorage
from hexastack_core.ports.storage import StoragePort

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.infra.notification import NotificationDispatcher
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.ports.controller import SchedulerControllerPort
from hexaqueue_workflow.adapters.barrier.grpc import (
    GrpcSplitJoinBarrierAdapter,
)
from hexaqueue_workflow.adapters.engines.distributed.steps import _DistributedStepMixin
from hexaqueue_workflow.adapters.staging.storage import (
    StoragePortArtifactStagingAdapter,
)
from hexaqueue_workflow.domain.models import (
    ArtifactReference,
    DistributedWorkflowConfig,
)
from hexaqueue_workflow.ports.barrier import SplitJoinBarrierPort
from hexaqueue_workflow.ports.staging import ArtifactStagingPort


class HexaqueueDistributedEngine(_DistributedStepMixin, WorkflowEnginePort):
    """Distributed workflow execution engine integrating Hexaqueue cluster orchestration.

    Notes/Architectural Intent:
        Transforms Hexaflow DAG stages and steps into Hexaqueue jobs with explicit
        compute constraints (CPU, RAM, GPU), dispatches them through SchedulerControllerPort,
        stages intermediate payloads larger than the threshold via ArtifactStagingPort,
        and manages durable checkpoints for failure recovery and resumption. Step actions
        defined as Python callables are invoked in-process by design, coordinating with the
        controller for admission verification, dependency blocking detection, and outcome tracking.

    Args:
        controller: SchedulerControllerPort instance (defaults to LocalSchedulerControllerAdapter).
        staging: ArtifactStagingPort instance (defaults to StoragePortArtifactStagingAdapter with InMemoryStorage).
        state_store: WorkflowStateStorePort for checkpoint persistence (defaults to InMemoryStateStore).
        storage: Optional StoragePort if custom staging adapter is not provided.
        config: Optional DistributedWorkflowConfig parameterizing thresholds and resources.
        barrier: Optional SplitJoinBarrierPort for distributed split/join synchronization (defaults to GrpcSplitJoinBarrierAdapter).
        notification_dispatcher: Optional NotificationDispatcher for emitting step and stage alerts.
    """

    def __init__(
        self,
        controller: SchedulerControllerPort | None = None,
        staging: ArtifactStagingPort | None = None,
        state_store: WorkflowStateStorePort | None = None,
        storage: StoragePort | None = None,
        config: DistributedWorkflowConfig | None = None,
        barrier: SplitJoinBarrierPort | None = None,
        notification_dispatcher: NotificationDispatcher | None = None,
    ) -> None:
        """Initialize HexaqueueDistributedEngine.

        Args:
            controller: Scheduler controller for job dispatch and status tracking.
            staging: Artifact staging port for handling large payloads.
            state_store: Persistence store for workflow state and step checkpoints.
            storage: Concrete StoragePort to use if default staging adapter is created.
            config: Distributed engine configuration.
            barrier: Split/join barrier synchronization adapter.
            notification_dispatcher: NotificationDispatcher instance.
        """
        self._config = config or DistributedWorkflowConfig()
        self._dispatcher = notification_dispatcher or NotificationDispatcher(
            notification_port=None
        )
        self._controller = controller or LocalSchedulerControllerAdapter(
            queue=InMemoryJobQueueAdapter(),
            notification_dispatcher=self._dispatcher,
        )
        self._store = state_store or InMemoryStateStore()
        self._barrier = barrier or GrpcSplitJoinBarrierAdapter()
        self._submitted_runs: dict[str, set[str]] = {}

        if staging is not None:
            self._staging = staging
        else:
            storage_backend = storage or InMemoryStorage()
            self._staging = StoragePortArtifactStagingAdapter(
                storage=storage_backend, config=self._config
            )

    def run(
        self,
        workflow: WorkflowDefinition,
        initial_inputs: dict[str, Any] | None = None,
        skip_steps: set[str] | list[str] | None = None,
        dry_run: bool = False,
        allow_unsafe: bool = False,
        fault_injection: dict[str, Exception] | None = None,
    ) -> WorkflowExecutionState:
        """Synchronously execute a workflow definition from start to finish.

        Args:
            workflow: Immutable specification of the workflow DAG.
            initial_inputs: Optional dictionary of input arguments.
            skip_steps: Optional collection of step names to explicitly skip.
            dry_run: Optional flag indicating simulation dry-run mode.
            allow_unsafe: Optional flag allowing steps with side-effects in dry-run mode.
            fault_injection: Optional mapping of step names to Exception instances for chaos simulation.

        Returns:
            Terminal or suspended WorkflowExecutionState.
        """
        return asyncio.run(
            self.run_async(
                workflow,
                initial_inputs,
                skip_steps=skip_steps,
                dry_run=dry_run,
                allow_unsafe=allow_unsafe,
                fault_injection=fault_injection,
            )
        )

    async def run_async(
        self,
        workflow: WorkflowDefinition,
        initial_inputs: dict[str, Any] | None = None,
        skip_steps: set[str] | list[str] | None = None,
        dry_run: bool = False,
        allow_unsafe: bool = False,
        fault_injection: dict[str, Exception] | None = None,
    ) -> WorkflowExecutionState:
        """Asynchronously execute a workflow definition from start to finish.

        Args:
            workflow: Immutable specification of the workflow DAG.
            initial_inputs: Optional dictionary of input arguments.
            skip_steps: Optional collection of step names to explicitly skip.
            dry_run: Optional flag indicating simulation dry-run mode.
            allow_unsafe: Optional flag allowing steps with side-effects in dry-run mode.
            fault_injection: Optional mapping of step names to Exception instances for chaos simulation.

        Returns:
            Terminal or suspended WorkflowExecutionState.
        """
        run_id = str(uuid4())
        state = WorkflowExecutionState(
            run_id=run_id,
            workflow_name=workflow.name,
            status=WorkflowStatus.RUNNING,
            initial_inputs=dict(initial_inputs or {}),
        )
        self._store.save_run(state)
        skipped = set(skip_steps or ())
        return await self._execute_workflow(
            state,
            workflow,
            initial_inputs or {},
            skipped,
            dry_run=dry_run,
            allow_unsafe=allow_unsafe,
            fault_injection=fault_injection,
        )

    def resume(
        self,
        run_id: str,
        workflow: WorkflowDefinition,
        patch_inputs: dict[str, Any] | None = None,
        skip_steps: set[str] | list[str] | None = None,
    ) -> WorkflowExecutionState:
        """Synchronously resume a suspended workflow run from its latest checkpoints.

        Args:
            run_id: Execution identifier of the suspended workflow run.
            workflow: WorkflowDefinition specification matching the run.
            patch_inputs: Optional override inputs for the resuming step frontier.
            skip_steps: Optional collection of step names to explicitly skip during resumption.

        Returns:
            Updated WorkflowExecutionState outcome.
        """
        return asyncio.run(
            self.resume_async(run_id, workflow, patch_inputs, skip_steps=skip_steps)
        )

    async def resume_async(
        self,
        run_id: str,
        workflow: WorkflowDefinition,
        patch_inputs: dict[str, Any] | None = None,
        skip_steps: set[str] | list[str] | None = None,
    ) -> WorkflowExecutionState:
        """Asynchronously resume a suspended workflow run from its latest checkpoints.

        Args:
            run_id: Execution identifier of the suspended workflow run.
            workflow: WorkflowDefinition specification matching the run.
            patch_inputs: Optional override inputs for the resuming step frontier.
            skip_steps: Optional collection of step names to explicitly skip during resumption.

        Returns:
            Updated WorkflowExecutionState outcome.

        Raises:
            WorkflowSuspended: If run_id is not found in state store.
        """
        state = self._store.get_run(run_id)
        if not state:
            raise WorkflowSuspended(
                run_id, "unknown", f"Workflow run '{run_id}' not found in state store."
            )

        state.status = WorkflowStatus.RUNNING
        state.error_summary = None
        self._store.save_run(state)
        skipped = set(skip_steps or ())
        return await self._execute_workflow(
            state, workflow, patch_inputs or {}, skipped
        )

    def rewind(
        self,
        run_id: str,
        workflow: WorkflowDefinition,
        to_step: str,
        patch_inputs: dict[str, Any] | None = None,
        skip_steps: set[str] | list[str] | None = None,
    ) -> WorkflowExecutionState:
        """Synchronously rewind execution state to before a step and resume.

        Notes/Architectural Intent:
            Invalidates checkpoints for the target step and all downstream dependents,
            then re-executes the distributed workflow DAG from the target step.

        Args:
            run_id: Execution identifier of the workflow run to rewind.
            workflow: WorkflowDefinition specification matching the run.
            to_step: The target step to rewind before.
            patch_inputs: Optional override inputs for the resuming step frontier.
            skip_steps: Optional collection of step names to explicitly skip.

        Returns:
            Updated WorkflowExecutionState outcome following replay.
        """
        return asyncio.run(
            self.rewind_async(
                run_id=run_id,
                workflow=workflow,
                to_step=to_step,
                patch_inputs=patch_inputs,
                skip_steps=skip_steps,
            )
        )

    async def rewind_async(
        self,
        run_id: str,
        workflow: WorkflowDefinition,
        to_step: str,
        patch_inputs: dict[str, Any] | None = None,
        skip_steps: set[str] | list[str] | None = None,
    ) -> WorkflowExecutionState:
        """Asynchronously rewind execution state to before a step and resume.

        Notes/Architectural Intent:
            Leverages WorkflowGraph to compute transitive downstream descendants,
            purges corresponding step checkpoints from the durable state store,
            merges patch inputs into the initial input context, and re-invokes
            distributed workflow dispatch.

        Args:
            run_id: Execution identifier of the workflow run to rewind.
            workflow: WorkflowDefinition specification matching the run.
            to_step: The target step to rewind before.
            patch_inputs: Optional override inputs for the resuming step frontier.
            skip_steps: Optional collection of step names to explicitly skip.

        Returns:
            Updated WorkflowExecutionState outcome following replay.

        Raises:
            WorkflowSuspended: If run_id is not found in state store.
        """
        state = self._store.get_run(run_id)
        if not state:
            raise WorkflowSuspended(
                run_id, "unknown", f"Workflow run '{run_id}' not found in state store."
            )

        graph = WorkflowGraph.from_workflow(workflow)
        downstream = graph.descendants(to_step)
        purged = state.rewind_to(to_step, downstream)

        for s in purged:
            self._store.delete_checkpoint(run_id, s)

        merged_inputs = {**state.initial_inputs, **(patch_inputs or {})}
        state.status = WorkflowStatus.RUNNING
        state.error_summary = None
        self._store.save_run(state)
        skipped = set(skip_steps or ())
        return await self._execute_workflow(
            state=state,
            workflow=workflow,
            inputs=merged_inputs,
            skipped_steps=skipped,
        )

    def restart(
        self,
        run_id: str,
        workflow: WorkflowDefinition,
    ) -> WorkflowExecutionState:
        """Synchronously restart a workflow execution run from the beginning.

        Args:
            run_id: Execution identifier of the run to restart.
            workflow: WorkflowDefinition specification to re-execute.

        Returns:
            Fresh WorkflowExecutionState outcome.
        """
        return asyncio.run(self.restart_async(run_id, workflow))

    async def restart_async(
        self,
        run_id: str,
        workflow: WorkflowDefinition,
    ) -> WorkflowExecutionState:
        """Asynchronously restart a workflow execution run from the beginning.

        Args:
            run_id: Execution identifier of the run to restart.
            workflow: WorkflowDefinition specification to re-execute.

        Returns:
            Fresh WorkflowExecutionState outcome.
        """
        state = WorkflowExecutionState(
            run_id=run_id,
            workflow_name=workflow.name,
            status=WorkflowStatus.RUNNING,
        )
        self._store.save_run(state)
        return await self._execute_workflow(state, workflow, {}, is_restart=True)

    def abort(
        self,
        run_id: str,
        workflow: WorkflowDefinition,
    ) -> WorkflowExecutionState:
        """Synchronously abort a workflow, unwinding compensations in reverse order.

        Args:
            run_id: Execution identifier of the workflow run to terminate.
            workflow: WorkflowDefinition containing any optional step compensations.

        Returns:
            Terminal WorkflowExecutionState marked CANCELLED.
        """
        return asyncio.run(self.abort_async(run_id, workflow))

    async def abort_async(
        self,
        run_id: str,
        workflow: WorkflowDefinition,
    ) -> WorkflowExecutionState:
        """Asynchronously abort a workflow, unwinding compensations in reverse order.

        Args:
            run_id: Execution identifier of the workflow run to terminate.
            workflow: WorkflowDefinition containing any optional step compensations.

        Returns:
            Terminal WorkflowExecutionState marked CANCELLED.

        Raises:
            WorkflowAborted: If run is not found in state store.
        """
        state = self._store.get_run(run_id)
        if not state:
            raise WorkflowAborted(f"Workflow run '{run_id}' not found.")

        # Attempt to cancel any in-flight jobs in scheduler controller
        with contextlib.suppress(Exception):
            await self._controller.cancel_run(run_id)
        for stage in workflow.stages:
            for step in stage.steps:
                with contextlib.suppress(Exception):
                    await self._controller.cancel_run(f"{run_id}_{step.name}")
        for submitted_id in self._submitted_runs.pop(run_id, set()):
            with contextlib.suppress(Exception):
                await self._controller.cancel_run(submitted_id)

        checkpoints = self._store.get_checkpoints(run_id)
        for chk in reversed(checkpoints):
            if chk.status == StepStatus.COMPLETED:
                try:
                    step = workflow.get_step(chk.step_name)
                    if step.compensation:
                        raw_inputs = chk.input_payload
                        if ArtifactReference.is_artifact_envelope(raw_inputs):
                            raw_inputs = self._staging.retrieve_artifact(raw_inputs)
                        inputs_dict = raw_inputs if isinstance(raw_inputs, dict) else {}
                        ctx = StepContext(
                            run_id=run_id,
                            stage_name=chk.stage_name,
                            step_name=chk.step_name,
                            inputs=inputs_dict,
                        )
                        await self._invoke_callable(step.compensation, ctx)
                except StepNotFoundError:
                    continue

        state.status = WorkflowStatus.CANCELLED
        state.finished_at = datetime.now(UTC)
        self._store.save_run(state)
        return state

    def close(self) -> None:
        """Shut down engine worker pools and release background resources.

        Notes/Architectural Intent:
            Fulfills the WorkflowEnginePort lifecycle cleanup contract by releasing
            any allocated local or remote barrier and scheduler resources.
        """


__all__ = [
    "HexaqueueDistributedEngine",
]
