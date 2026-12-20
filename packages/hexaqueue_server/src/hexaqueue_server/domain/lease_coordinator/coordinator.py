"""Cluster test slice lease coordinator and worker dispatch engine.

Notes/Architectural Intent:
    Orchestrates pull-based distributed test slice execution across scale-to-zero
    compute worker pools. Manages worker node registrations, time-bounded slice
    leases with automatic heartbeat-driven renewal, OCI Pre-Authenticated Request
    (PAR) URL vending for content-addressable storage (CAS) collateral and coverage,
    and automatic re-enqueueing on worker dropouts.
"""

from collections.abc import Callable

from hexaqueue_server.domain.lease_coordinator.autoscaling import _ScalingMixin
from hexaqueue_server.domain.lease_coordinator.leases import _LeaseExecutionMixin
from hexaqueue_server.domain.lease_coordinator.state import (
    normalize_pool_ids as _normalize_pool_ids,
)

__all__ = [
    "_normalize_pool_ids",
    "SliceLeaseCoordinator",
]


class SliceLeaseCoordinator(_ScalingMixin, _LeaseExecutionMixin):
    """Coordinates pull-based slice leasing and aggregation across cluster workers.

    Notes/Architectural Intent:
        Completely thread-safe and async-first using asyncio locks and conditions.
        Enables seamless scale-to-zero execution where workers pull slices, report coverage
        to cloud object storage via PARs, and terminate when queues drain.
    """

    def set_alert_callback(self, callback: Callable[..., object] | None) -> None:
        """Attach an operational alert callback (e.g. NotificationDispatcher.dispatch_ops_alert)."""
        self._alert_callback = callback

    def set_controller(self, controller: object) -> None:
        """Attach scheduler controller to coordinator for job lifecycle synchronizations.

        Args:
            controller: SchedulerControllerPort instance.
        """
        self._controller = controller

    @property
    def controller(self) -> object:
        """Return the bound scheduler controller instance."""
        return self._controller

    @property
    def accepting_jobs(self) -> bool:
        """Return whether the cluster is currently accepting new jobs."""
        return self._accepting_jobs

    @property
    def intake_pause_reason(self) -> str | None:
        """Return optional operator reason when job intake is paused."""
        return self._intake_pause_reason

    def set_intake_state(self, accepting_jobs: bool, reason: str | None = None) -> None:
        """Pause or resume cluster job intake for maintenance or local-runner fallback.

        Args:
            accepting_jobs: Whether new jobs should be accepted by readiness probes.
            reason: Optional operator explanation when pausing intake.
        """
        self._accepting_jobs = bool(accepting_jobs)
        if self._accepting_jobs:
            self._intake_pause_reason = None
        else:
            cleaned = reason.strip() if isinstance(reason, str) else ""
            self._intake_pause_reason = cleaned or None
