"""Lease coordinator persistence port for surviving controller restarts.

Notes/Architectural Intent:
    Decouples ``SliceLeaseCoordinator`` from concrete storage backends (Oracle
    Autonomous Database, SQLite, or in-memory test doubles) so worker
    registrations, active leases, and pending slice tasks survive controller
    daemon restarts without polluting domain scheduling logic.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from datetime import datetime

from hexaqueue_core.domain.lease import (
    SliceLease,
    SliceTaskDescriptor,
    WorkerRegistration,
)

__all__ = [
    "LeaseCoordinatorStorePort",
]


class LeaseCoordinatorStorePort(ABC):
    """Abstract driven port for persisting ``SliceLeaseCoordinator`` runtime state.

    Notes/Architectural Intent:
        Stores the three durable collections needed to survive controller restarts:
        registered workers (with last-seen heartbeat timestamp), active leases,
        and pending tasks. Ephemeral asyncio Events and log buffers stay in memory.
    """

    @abstractmethod
    async def save_worker(self, reg: WorkerRegistration, last_seen: datetime) -> None:
        """Persist or update a registered worker and its last heartbeat timestamp.

        Args:
            reg: Worker registration metadata.
            last_seen: UTC timestamp of the worker's latest heartbeat.
        """

    @abstractmethod
    async def delete_worker(self, worker_id: str) -> None:
        """Remove a deregistered worker from durable storage.

        Args:
            worker_id: Unique worker identifier to remove.
        """

    @abstractmethod
    async def load_workers(self) -> Sequence[tuple[WorkerRegistration, datetime]]:
        """Load all persisted worker registrations and last-seen timestamps.

        Returns:
            Sequence of ``(WorkerRegistration, last_seen_utc)`` tuples.
        """

    @abstractmethod
    async def save_active_lease(self, lease: SliceLease) -> None:
        """Persist or update an active slice lease record.

        Args:
            lease: Active ``SliceLease`` contract to save.
        """

    @abstractmethod
    async def delete_active_lease(self, lease_id: str) -> None:
        """Delete a completed, expired, or cancelled active lease.

        Args:
            lease_id: Unique lease identifier to remove.
        """

    @abstractmethod
    async def load_active_leases(self) -> Sequence[SliceLease]:
        """Load all persisted active leases.

        Returns:
            Sequence of ``SliceLease`` instances.
        """

    @abstractmethod
    async def save_pending_task(self, task: SliceTaskDescriptor) -> None:
        """Persist or update a pending slice or job task descriptor.

        Args:
            task: Pending ``SliceTaskDescriptor`` payload to save.
        """

    @abstractmethod
    async def delete_pending_task(self, slice_id: str) -> None:
        """Delete a pending task once leased or cancelled.

        Args:
            slice_id: Unique slice or job identifier to remove.
        """

    @abstractmethod
    async def load_pending_tasks(self) -> Sequence[SliceTaskDescriptor]:
        """Load all persisted pending tasks ordered by creation time ascending.

        Returns:
            Sequence of ``SliceTaskDescriptor`` instances.
        """
