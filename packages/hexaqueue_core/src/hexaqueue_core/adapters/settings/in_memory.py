"""In-memory cluster settings adapter for hermetic unit and integration tests.

Notes/Architectural Intent:
    Stores ``ClusterSettingRecord`` instances in a process-local dictionary
    keyed by namespace, providing zero-I/O hermetic test isolation while
    exercising the full ``ClusterSettingsPort`` precedence and secret contract.
"""

from __future__ import annotations

from hexaqueue_core.domain.settings import ClusterSettingRecord
from hexaqueue_core.ports.settings import ClusterSettingsPort

__all__ = [
    "InMemoryClusterSettingsAdapter",
]


class InMemoryClusterSettingsAdapter(ClusterSettingsPort):
    """Hermetic in-memory implementation of ``ClusterSettingsPort``."""

    def __init__(self) -> None:
        """Initialize an empty in-memory settings store."""
        self._records: dict[str, ClusterSettingRecord] = {}

    async def get_record(self, namespace: str) -> ClusterSettingRecord | None:
        """Return stored record for ``namespace`` or ``None``."""
        return self._records.get(namespace)

    async def put_record(self, record: ClusterSettingRecord) -> ClusterSettingRecord:
        """Store or overwrite ``record`` in memory."""
        self._records[record.namespace] = record
        return record

    async def delete_record(self, namespace: str) -> bool:
        """Delete persisted override for ``namespace`` if present."""
        return self._records.pop(namespace, None) is not None

    async def list_records(self) -> list[ClusterSettingRecord]:
        """Return all stored records sorted by namespace."""
        return [self._records[k] for k in sorted(self._records)]
