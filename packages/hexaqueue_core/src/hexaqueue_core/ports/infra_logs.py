"""Cloud-agnostic port interface for querying infrastructure logs.

Notes/Architectural Intent:
    Abstracts read-only queries against provider infrastructure logs
    (worker systemd journal and subnet flow logs) behind a hexagonal port,
    keeping job execution logs strictly in Hexaqueue's own storage/CAS.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from hexaqueue_core.domain.infra_logs import InfraLogQuery, InfraLogQueryResult

__all__ = [
    "InfraLogQueryPort",
]


class InfraLogQueryPort(ABC):
    """Abstract port for read-only infrastructure log queries.

    Notes/Architectural Intent:
        Implementations must be read-only (controller/operator scoped) and
        degrade gracefully when cloud logging is unconfigured or the optional
        cloud SDK extra is not installed.
    """

    @abstractmethod
    def is_enabled(self) -> bool:
        """Return True if infrastructure log querying is configured and active.

        Returns:
            Boolean indicating whether the backend can serve queries.

        Notes/Architectural Intent:
            Allows callers to surface an explicit unconfigured/disabled state
            without triggering a remote cloud API call.
        """

    @abstractmethod
    async def query_logs(self, query: InfraLogQuery) -> InfraLogQueryResult:
        """Query infrastructure logs matching the supplied filter specification.

        Args:
            query: Typed InfraLogQuery filter parameters.

        Returns:
            InfraLogQueryResult containing normalized entries and backend status.

        Raises:
            HexaqueueError: If the underlying cloud logging query fails fatally.

        Notes/Architectural Intent:
            Returns an empty InfraLogQueryResult with ``enabled=False`` when
            unconfigured rather than raising.
        """
