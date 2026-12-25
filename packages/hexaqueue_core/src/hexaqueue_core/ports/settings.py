"""Abstract port interface for durable cluster runtime settings.

Notes/Architectural Intent:
    Defines ``ClusterSettingsPort`` in ``hexaqueue_core.ports`` so all
    control-plane subsystems (budget strategy, cluster intake pause,
    notification routing) share a single hexagonal contract for persisting,
    resolving, and resetting runtime overrides with config-drift detection
    and secret hygiene.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Collection, Mapping
from datetime import UTC, datetime

from hexastack_core.ports.composite import single_adapter_only

from hexaqueue_core.domain.settings import (
    ClusterSettingRecord,
    ResolvedNamespaceSettings,
    SettingSource,
    SettingsPrecedenceMode,
    compute_config_hash,
    protect_settings_dict,
    resolve_namespace_settings,
)

__all__ = [
    "ClusterSettingsPort",
]


@single_adapter_only
class ClusterSettingsPort(ABC):
    """Abstract port for durable, precedence-aware cluster settings storage.

    Notes/Architectural Intent:
        Concrete adapters implement only the four storage primitives
        (``get_record``, ``put_record``, ``delete_record``, ``list_records``),
        while shared precedence resolution, config-hash drift detection, and
        at-rest secret encryption are enforced uniformly by the base port.
    """

    @abstractmethod
    async def get_record(self, namespace: str) -> ClusterSettingRecord | None:
        """Fetch raw persisted override record for a namespace.

        Args:
            namespace: Logical settings namespace (e.g. ``budget``).

        Returns:
            Persisted ``ClusterSettingRecord`` if present, otherwise ``None``.

        Raises:
            HexaqueueError: If the underlying storage backend fails.
        """

    @abstractmethod
    async def put_record(self, record: ClusterSettingRecord) -> ClusterSettingRecord:
        """Persist or overwrite a namespace override record.

        Args:
            record: Validated ``ClusterSettingRecord`` to store.

        Returns:
            The persisted ``ClusterSettingRecord``.

        Raises:
            HexaqueueError: If persistence fails.
        """

    @abstractmethod
    async def delete_record(self, namespace: str) -> bool:
        """Delete any persisted override for a namespace.

        Args:
            namespace: Logical settings namespace to reset.

        Returns:
            True if a persisted record existed and was removed, False otherwise.

        Raises:
            HexaqueueError: If deletion fails.
        """

    @abstractmethod
    async def list_records(self) -> list[ClusterSettingRecord]:
        """List all persisted namespace override records.

        Returns:
            List of stored ``ClusterSettingRecord`` instances.

        Raises:
            HexaqueueError: If listing fails.
        """

    async def resolve_namespace(
        self,
        namespace: str,
        env_defaults: Mapping[str, object],
        *,
        precedence: SettingsPrecedenceMode | None = None,
        secret_keys: Collection[str] | None = None,
        encryption_key: str | None = None,
        mask_secrets: bool = False,
    ) -> ResolvedNamespaceSettings:
        """Resolve effective settings for a namespace against startup env defaults.

        Args:
            namespace: Logical settings namespace.
            env_defaults: Startup configuration mapping from ``server.env`` / CLI.
            precedence: Optional explicit precedence mode override.
            secret_keys: Optional explicit sensitive field names.
            encryption_key: Optional encryption key override.
            mask_secrets: If True, masks sensitive values for API/UI projection.

        Returns:
            ``ResolvedNamespaceSettings`` with effective values and drift status.

        Raises:
            HexaqueueConfigError: If secret decryption or precedence config fails.
            HexaqueueError: If storage lookup fails.
        """
        persisted = await self.get_record(namespace)
        return resolve_namespace_settings(
            namespace=namespace,
            env_defaults=env_defaults,
            persisted=persisted,
            precedence=precedence,
            secret_keys=secret_keys,
            encryption_key=encryption_key,
            mask_secrets=mask_secrets,
        )

    async def save_namespace(
        self,
        namespace: str,
        values: Mapping[str, object],
        *,
        env_defaults: Mapping[str, object] | None = None,
        updated_by: str = "system",
        secret_keys: Collection[str] | None = None,
        encryption_key: str | None = None,
    ) -> ClusterSettingRecord:
        """Encrypt sensitive fields and persist a namespace override.

        Args:
            namespace: Logical settings namespace.
            values: Updated settings key-value payload.
            env_defaults: Startup env defaults used to record ``config_hash``.
            updated_by: Actor identity performing the update.
            secret_keys: Optional explicit sensitive field names.
            encryption_key: Optional encryption key override.

        Returns:
            The persisted ``ClusterSettingRecord``.

        Raises:
            HexaqueueConfigError: If literal secrets lack an encryption key.
            HexaqueueError: If storage persistence fails.
        """
        protected = protect_settings_dict(
            values,
            secret_keys=secret_keys,
            encryption_key=encryption_key,
        )
        base_hash = compute_config_hash(env_defaults or {})
        record = ClusterSettingRecord(
            namespace=namespace,
            values=protected,
            source=SettingSource.PERSISTED,
            config_hash=base_hash,
            updated_at=datetime.now(UTC),
            updated_by=updated_by,
        )
        return await self.put_record(record)

    async def reset_namespace(self, namespace: str) -> bool:
        """Reset a namespace by deleting its persisted override.

        Args:
            namespace: Logical settings namespace to reset to env defaults.

        Returns:
            True if a persisted override was removed, False if none existed.
        """
        return await self.delete_record(namespace)
