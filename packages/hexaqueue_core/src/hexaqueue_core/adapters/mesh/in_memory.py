"""In-memory ``MeshAuthKeyPort`` adapter for local development and testing.

Notes/Architectural Intent:
    Deterministically mints synthetic single-use ephemeral ``MeshAuthKey``
    instances and records non-secret mint history for unit and property tests
    without touching the Tailscale API.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import SecretStr

from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.mesh import MeshAuthKey
from hexaqueue_core.ports.mesh import MeshAuthKeyPort


class InMemoryMeshAuthKeyAdapter(MeshAuthKeyPort):
    """Hermetic in-memory implementation of ``MeshAuthKeyPort``."""

    def __init__(self, key_prefix: str = "tskey-auth-mem") -> None:
        self._key_prefix = key_prefix
        self.minted_keys: list[MeshAuthKey] = []

    async def mint_worker_key(
        self,
        *,
        description: str = "hexaqueue-worker",
        tags: Sequence[str] = ("tag:hq-worker",),
        ttl_seconds: int = 3600,
    ) -> MeshAuthKey:
        """Mint a synthetic single-use ephemeral worker key.

        Args:
            description: Audit description for the key.
            tags: ACL tags applied to joining devices.
            ttl_seconds: Key lifetime in seconds (must be in ``[60, 86400]``).

        Returns:
            Newly minted ``MeshAuthKey``.

        Raises:
            HexaqueueError: If ``ttl_seconds`` is out of bounds or tags invalid.
        """
        if not (60 <= ttl_seconds <= 86400):
            msg = f"ttl_seconds must be between 60 and 86400, got {ttl_seconds}"
            raise HexaqueueError(msg)
        key_id = f"k-{uuid4().hex[:12]}"
        try:
            mesh_key = MeshAuthKey(
                key=SecretStr(f"{self._key_prefix}-{key_id}-{uuid4().hex[:8]}"),
                key_id=key_id,
                tags=tuple(tags),
                ephemeral=True,
                reusable=False,
                preauthorized=True,
                expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
                description=description,
            )
        except ValueError as err:
            msg = f"Invalid mesh key parameters: {err}"
            raise HexaqueueError(msg) from err
        self.minted_keys.append(mesh_key)
        return mesh_key


__all__ = [
    "InMemoryMeshAuthKeyAdapter",
]
