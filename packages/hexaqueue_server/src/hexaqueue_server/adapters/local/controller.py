"""Standalone in-process scheduler controller adapter.

Notes/Architectural Intent:
    Orchestrates job queues, DAG dependency resolution, and state roll-up
    in-process without requiring external database or cluster daemon overhead.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from hexaqueue_collateral.ports.service import CollateralServicePort
from hexaqueue_core.domain.config import ExecutionMode
from hexaqueue_core.domain.coordination import CrossLoopAsyncLock
from hexaqueue_core.domain.dag import JobDagEngine
from hexaqueue_core.domain.freetier import FreeTierGovernor
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.node import (
    ComputeNodeProfile,
)
from hexaqueue_core.domain.retry import DeadLetterRecord
from hexaqueue_core.infra.notification import NotificationDispatcher
from hexaqueue_core.ports.budget import BudgetAccountingPort, CostRateModelPort
from hexaqueue_core.ports.coordination import LeaderElectionPort
from hexaqueue_core.ports.queue import JobQueuePort
from hexaqueue_monitor.ports.monitor import ClusterMonitorPort
from hexaqueue_server.adapters.local.hydration import _HydrationAndRunsMixin
from hexaqueue_server.adapters.local.lifecycle import _JobLifecycleMixin
from hexaqueue_server.adapters.local.nodes_and_placement import _NodesAndPlacementMixin
from hexaqueue_server.domain.models import RunStatusReport, RunSubmission
from hexaqueue_server.domain.placement import (
    WarmCachePlacementEngine,
)
from hexaqueue_server.ports.controller import SchedulerControllerPort
from hexaqueue_server.ports.storage import SchedulerStoragePort


def _resolve_run_owner(run_spec: Any) -> str:
    """Resolve run owner from RunSpec.owner or legacy `owner:` tag."""
    if getattr(run_spec, "owner", "default") != "default":
        return str(run_spec.owner)
    for tag in getattr(run_spec, "tags", ()):
        if tag.startswith("owner:"):
            return str(tag.split(":", 1)[1])
    return "default"


class LocalSchedulerControllerAdapter(
    _HydrationAndRunsMixin,
    _JobLifecycleMixin,
    _NodesAndPlacementMixin,
    SchedulerControllerPort,
):
    """In-process scheduler controller implementation."""

    def __init__(
        self,
        queue: JobQueuePort,
        notification_dispatcher: NotificationDispatcher | None = None,
        governor: FreeTierGovernor | None = None,
        mode: ExecutionMode = ExecutionMode.DEVELOPMENT,
        leader_election: LeaderElectionPort | None = None,
        controller_id: str = "controller-main",
        placement_engine: WarmCachePlacementEngine | None = None,
        collateral_service: CollateralServicePort | None = None,
        budget_port: BudgetAccountingPort | None = None,
        cost_model: CostRateModelPort | None = None,
        cluster_monitor: ClusterMonitorPort | None = None,
        lease_coordinator: Any = None,
        storage: SchedulerStoragePort | None = None,
    ) -> None:
        """Initialize controller with task queue and optional notification dispatcher.

        Args:
            queue: Underlying JobQueuePort implementation (e.g. InMemoryJobQueueAdapter).
            notification_dispatcher: Optional NotificationDispatcher for cluster lifecycle alerts.
            governor: Optional FreeTierGovernor for zero-cost resource clamping.
            mode: Cluster execution mode (e.g. ExecutionMode.FREE_TIER).
            leader_election: Optional LeaderElectionPort for HA active/standby leases.
            controller_id: Unique identifier of this controller instance.
            placement_engine: Optional WarmCachePlacementEngine for warm cache aware scheduling.
            collateral_service: Optional CollateralServicePort for automated collateral pinning/unpinning.
            budget_port: Optional BudgetAccountingPort for two-phase budget reservation holds.
            cost_model: Optional CostRateModelPort for translating job resource requirements to credit estimates.
            cluster_monitor: Optional ClusterMonitorPort for hardware telemetry pulses.
            lease_coordinator: Optional SliceLeaseCoordinator for unified cluster pull-leasing.
            storage: Optional SchedulerStoragePort for durable run, job, node, and telemetry persistence.

        Notes/Architectural Intent:
            When operating under Free-Tier Safety Mode (`mode == ExecutionMode.FREE_TIER`
            or when a governor is provided), any candidate job requesting non-zero GPUs,
            excessive CPUs/RAM, or non-free cloud regions is immediately clamped and
            transitioned to BLOCKED with reason 'FREE_TIER_CAPACITY_EXCEEDED'.
        """
        self._queue = queue
        self._dispatcher = notification_dispatcher or NotificationDispatcher()
        if governor is not None and mode == ExecutionMode.DEVELOPMENT:
            self._mode = ExecutionMode.FREE_TIER
        else:
            self._mode = mode
        self._governor = governor or (
            FreeTierGovernor() if self._mode == ExecutionMode.FREE_TIER else None
        )
        self._leader_election = leader_election
        self._controller_id = controller_id
        self._is_active_leader = leader_election is None
        if self._leader_election is not None:
            self._leader_election.on_elected(self._handle_leader_elected)
            self._leader_election.on_deposed(self._handle_leader_deposed)
        self._placement_engine = placement_engine or WarmCachePlacementEngine()
        self._collateral_service = collateral_service
        self._budget_port = budget_port
        self._cost_model = cost_model
        self._cluster_monitor = cluster_monitor
        self._lease_coordinator = lease_coordinator
        self._on_run_terminal: Callable[[str, str], Awaitable[Any]] | None = None
        self._on_run_retried: Callable[[str], Awaitable[Any]] | None = None
        self._storage = storage
        self._hydrated = storage is None
        self._persisted_runs: dict[str, RunStatusReport] = {}
        self._job_reservations: dict[str, str] = {}
        self._runs: dict[str, RunSubmission] = {}
        self._jobs: dict[str, JobSpec] = {}
        self._dag_engines: dict[str, JobDagEngine] = {}
        self._nodes: dict[str, ComputeNodeProfile] = {}
        self._dead_letters: list[DeadLetterRecord] = []
        self._lock = CrossLoopAsyncLock()

    def set_lease_coordinator(self, coordinator: Any) -> None:
        """Attach or update the cluster SliceLeaseCoordinator."""
        self._lease_coordinator = coordinator

    def set_run_terminal_hook(self, hook: Callable[[str, str], Awaitable[Any]]) -> None:
        """Attach an async callback invoked when a run reaches a terminal state."""
        self._on_run_terminal = hook

    def set_run_retried_hook(self, hook: Callable[[str], Awaitable[Any]]) -> None:
        """Attach an async callback invoked when jobs in a run are retried."""
        self._on_run_retried = hook

    @property
    def is_active_leader(self) -> bool:
        """Return whether this controller is currently in active leader mode."""
        return self._is_active_leader

    def _handle_leader_elected(self, candidate_id: str) -> None:
        """Transition controller to active leader mode when elected."""
        if candidate_id == self._controller_id:
            self._is_active_leader = True

    def _handle_leader_deposed(self, candidate_id: str) -> None:
        """Transition controller to warm-standby follower mode when deposed."""
        if candidate_id == self._controller_id:
            self._is_active_leader = False

    def has_job(self, job_id: str) -> bool:
        """Check if job_id is registered in this controller."""
        return job_id in self._jobs
