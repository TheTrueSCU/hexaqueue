"""Shared runtime state base for standalone local scheduler controller mixins.

Notes/Architectural Intent:
    Centralizes mutable controller state and port references in one typed base
    class so ``_HydrationAndRunsMixin``, ``_JobLifecycleMixin``,
    ``_NodesAndPlacementMixin``, and ``LocalSchedulerControllerAdapter`` share a
    single source of truth without ``TYPE_CHECKING`` attribute stubs or
    ``__getattr__`` escapes.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from hexaqueue_collateral.ports.service import CollateralServicePort
from hexaqueue_core.domain.config import CspProvider, ExecutionMode
from hexaqueue_core.domain.coordination import CrossLoopAsyncLock
from hexaqueue_core.domain.dag import JobDagEngine
from hexaqueue_core.domain.freetier import FreeTierGovernor
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import TerminalOutcome
from hexaqueue_core.domain.node import ComputeNodeProfile
from hexaqueue_core.domain.retry import DeadLetterRecord
from hexaqueue_core.infra.notification import NotificationDispatcher
from hexaqueue_core.ports.budget import BudgetAccountingPort, CostRateModelPort
from hexaqueue_core.ports.coordination import LeaderElectionPort
from hexaqueue_core.ports.queue import JobQueuePort
from hexaqueue_monitor.ports.monitor import ClusterMonitorPort
from hexaqueue_server.domain.models import RunStatusReport, RunSubmission
from hexaqueue_server.domain.placement import WarmCachePlacementEngine
from hexaqueue_server.ports.storage import SchedulerStoragePort


class _LocalControllerBase:
    """Typed shared state container for ``LocalSchedulerControllerAdapter`` mixins.

    Notes/Architectural Intent:
        Defines every runtime attribute once with concrete annotations so static
        type checking covers cross-mixin interactions directly.
    """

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
        self._queue: JobQueuePort = queue
        self._dispatcher: NotificationDispatcher = (
            notification_dispatcher or NotificationDispatcher()
        )
        self._notification_dispatcher: NotificationDispatcher = self._dispatcher
        if governor is not None and mode == ExecutionMode.DEVELOPMENT:
            self._mode: ExecutionMode = ExecutionMode.FREE_TIER
        else:
            self._mode = mode
        self._governor: FreeTierGovernor | None = governor or (
            FreeTierGovernor() if self._mode == ExecutionMode.FREE_TIER else None
        )
        self._leader_election: LeaderElectionPort | None = leader_election
        self._controller_id: str = controller_id
        self._is_active_leader: bool = leader_election is None
        self._active_leader: bool = self._is_active_leader
        self._free_tier_enforced: bool = self._governor is not None
        self._node_timeout_seconds: float = 60.0
        if self._leader_election is not None:
            self._leader_election.on_elected(self._handle_leader_elected)
            self._leader_election.on_deposed(self._handle_leader_deposed)
        self._placement_engine: WarmCachePlacementEngine = (
            placement_engine or WarmCachePlacementEngine()
        )
        self._collateral_service: CollateralServicePort | None = collateral_service
        self._budget_port: BudgetAccountingPort | None = budget_port
        self._cost_model: CostRateModelPort | None = cost_model
        self._cluster_monitor: ClusterMonitorPort | None = cluster_monitor
        self._lease_coordinator: Any = lease_coordinator
        self._on_run_terminal: Callable[[str, str], Awaitable[Any]] | None = None
        self._run_terminal_hook: Callable[[str, str], Awaitable[Any]] | None = None
        self._on_run_retried: Callable[[str], Awaitable[Any]] | None = None
        self._storage: SchedulerStoragePort | None = storage
        self._hydrated: bool = storage is None
        self._persisted_runs: dict[str, RunStatusReport] = {}
        self._notified_terminal_runs: dict[str, tuple[str, str | None]] = {}
        self._suppress_terminal_notifications: bool = False
        self._job_reservations: dict[str, str] = {}
        self._runs: dict[str, RunSubmission] = {}
        self._jobs: dict[str, JobSpec] = {}
        self._dag_engines: dict[str, JobDagEngine] = {}
        self._nodes: dict[str, ComputeNodeProfile] = {}
        self._dead_letters: list[DeadLetterRecord] = []
        self._lock: CrossLoopAsyncLock = CrossLoopAsyncLock()

    def _handle_leader_elected(self, candidate_id: str) -> None:
        """Transition controller to active leader mode when elected."""
        if candidate_id == self._controller_id:
            self._is_active_leader = True
            self._active_leader = True

    def _handle_leader_deposed(self, candidate_id: str) -> None:
        """Transition controller to warm-standby follower mode when deposed."""
        if candidate_id == self._controller_id:
            self._is_active_leader = False
            self._active_leader = False

    async def _ensure_hydrated(self) -> None:
        """Hook implemented by ``_HydrationAndRunsMixin`` for lazy storage hydration."""
        raise NotImplementedError

    async def _persist_job(self, job: JobSpec) -> None:
        """Hook implemented by ``_HydrationAndRunsMixin`` for job persistence."""
        raise NotImplementedError

    async def _persist_node(self, node: ComputeNodeProfile) -> None:
        """Hook implemented by ``_HydrationAndRunsMixin`` for node persistence."""
        raise NotImplementedError

    async def _persist_run_unlocked(self, run_id: str) -> None:
        """Hook implemented by ``_HydrationAndRunsMixin`` for run persistence."""
        raise NotImplementedError

    async def _check_leadership(self) -> None:
        """Hook implemented by ``_HydrationAndRunsMixin`` for active-leader check."""
        raise NotImplementedError

    @staticmethod
    def _resolve_job_tenant(job: JobSpec) -> str:
        """Hook implemented by ``_HydrationAndRunsMixin`` for tenant resolution."""
        raise NotImplementedError

    @staticmethod
    def _resolve_job_provider(job: JobSpec) -> CspProvider:
        """Hook implemented by ``_HydrationAndRunsMixin`` for provider resolution."""
        raise NotImplementedError

    async def _settle_or_release_job_budget(
        self,
        job_id: str,
        outcome: TerminalOutcome,
        walltime_seconds: float | None = None,
        consumed_credits: float | None = None,
    ) -> None:
        """Hook implemented by ``_HydrationAndRunsMixin`` for budget settlement."""
        raise NotImplementedError

    async def get_run_status(self, run_id: str) -> RunStatusReport:
        """Hook implemented by ``_HydrationAndRunsMixin`` for run status lookup."""
        raise NotImplementedError

    async def _advance_dependents(
        self, submission: RunSubmission, dag: JobDagEngine
    ) -> None:
        """Hook implemented by ``_JobLifecycleMixin`` to advance DAG dependents."""
        raise NotImplementedError

    async def _check_and_notify_run_completion(self, submission: RunSubmission) -> None:
        """Hook implemented by ``_JobLifecycleMixin`` for run completion alerts."""
        raise NotImplementedError


__all__ = []
