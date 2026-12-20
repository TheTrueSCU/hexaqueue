"""Standalone in-process scheduler controller adapter.

Notes/Architectural Intent:
    Orchestrates job queues, DAG dependency resolution, and state roll-up
    in-process without requiring external database or cluster daemon overhead.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from hexaqueue_server.adapters.local.hydration import (
    _HydrationAndRunsMixin,
    _resolve_run_owner,
)
from hexaqueue_server.adapters.local.lifecycle import _JobLifecycleMixin
from hexaqueue_server.adapters.local.nodes_and_placement import _NodesAndPlacementMixin
from hexaqueue_server.ports.controller import SchedulerControllerPort

__all__ = [
    "_resolve_run_owner",
    "LocalSchedulerControllerAdapter",
]


class LocalSchedulerControllerAdapter(
    _HydrationAndRunsMixin,
    _JobLifecycleMixin,
    _NodesAndPlacementMixin,
    SchedulerControllerPort,
):
    """In-process scheduler controller implementation."""

    def set_lease_coordinator(self, coordinator: Any) -> None:
        """Attach or update the cluster SliceLeaseCoordinator."""
        self._lease_coordinator = coordinator

    def set_run_terminal_hook(self, hook: Callable[[str, str], Awaitable[Any]]) -> None:
        """Attach an async callback invoked when a run reaches a terminal state."""
        self._on_run_terminal = hook
        self._run_terminal_hook = hook

    def set_run_retried_hook(self, hook: Callable[[str], Awaitable[Any]]) -> None:
        """Attach an async callback invoked when jobs in a run are retried."""
        self._on_run_retried = hook

    @property
    def is_active_leader(self) -> bool:
        """Return whether this controller is currently in active leader mode."""
        return self._is_active_leader

    def has_job(self, job_id: str) -> bool:
        """Check if job_id is registered in this controller."""
        return job_id in self._jobs
