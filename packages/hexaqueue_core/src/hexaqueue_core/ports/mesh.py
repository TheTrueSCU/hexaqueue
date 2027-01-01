"""Zero-trust mesh authentication key minting port interface.

Notes/Architectural Intent:
    Decouples the autoscaler and pool governors from Tailscale's REST API so
    controllers can mint fresh single-use ephemeral ``tag:hq-worker`` keys on
    each scale-up across OCI, GCP, AWS, and Azure without static auth keys.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence

from hexaqueue_core.domain.mesh import MeshAuthKey


class MeshAuthKeyPort(ABC):
    """Abstract driven port for minting single-use ephemeral worker mesh keys."""

    @abstractmethod
    async def mint_worker_key(
        self,
        *,
        description: str = "hexaqueue-worker",
        tags: Sequence[str] = ("tag:hq-worker",),
        ttl_seconds: int = 3600,
    ) -> MeshAuthKey:
        """Mint a fresh single-use, ephemeral, preauthorized worker join key.

        Args:
            description: Non-secret audit description (e.g. pool identifier).
            tags: ACL tags to attach to the joining device.
            ttl_seconds: Lifetime of the unused auth key in seconds.

        Returns:
            ``MeshAuthKey`` containing secret key material and non-secret metadata.

        Raises:
            HexaqueueError: If key minting fails or parameters violate policy.
        """


__all__ = [
    "MeshAuthKeyPort",
]
