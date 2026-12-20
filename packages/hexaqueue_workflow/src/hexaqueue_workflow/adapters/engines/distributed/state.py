"""Shared runtime state base for distributed workflow execution engine.

Notes/Architectural Intent:
    Centralizes runtime dependencies and mutable run tracking for
    ``HexaqueueDistributedEngine`` and ``_DistributedStepMixin`` in one typed
    base class, eliminating ``TYPE_CHECKING`` attribute stubs.
"""

from typing import Any

from hexaflow.adapters.storage.in_memory import InMemoryStateStore
from hexaflow.ports.storage import WorkflowStateStorePort
from hexastack_core.adapters.storage.in_memory import InMemoryStorage
from hexastack_core.ports.storage import StoragePort

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.infra.notification import NotificationDispatcher
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.ports.controller import SchedulerControllerPort
from hexaqueue_workflow.adapters.barrier.grpc import GrpcSplitJoinBarrierAdapter
from hexaqueue_workflow.adapters.staging.storage import (
    StoragePortArtifactStagingAdapter,
)
from hexaqueue_workflow.domain.models import DistributedWorkflowConfig
from hexaqueue_workflow.ports.barrier import SplitJoinBarrierPort
from hexaqueue_workflow.ports.staging import ArtifactStagingPort


class _DistributedEngineBase:
    """Typed shared state container for ``HexaqueueDistributedEngine`` mixins.

    Notes/Architectural Intent:
        Defines every runtime dependency once with concrete annotations so static
        type checking covers cross-mixin calls directly.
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
        self._config: DistributedWorkflowConfig = config or DistributedWorkflowConfig()
        self._dispatcher: Any = notification_dispatcher or NotificationDispatcher(
            notification_port=None
        )
        self._controller: SchedulerControllerPort = (
            controller
            or LocalSchedulerControllerAdapter(
                queue=InMemoryJobQueueAdapter(),
                notification_dispatcher=self._dispatcher,
            )
        )
        self._store: WorkflowStateStorePort = state_store or InMemoryStateStore()
        self._barrier: SplitJoinBarrierPort = barrier or GrpcSplitJoinBarrierAdapter()
        self._submitted_runs: dict[str, set[str]] = {}

        if staging is not None:
            self._staging: ArtifactStagingPort = staging
        else:
            storage_backend = storage or InMemoryStorage()
            self._staging = StoragePortArtifactStagingAdapter(
                storage=storage_backend, config=self._config
            )


__all__ = []
