"""Unit tests for MeshAuthKeyPort ABC."""

from collections.abc import Sequence

from pydantic import SecretStr

from hexaqueue_core.domain.mesh import MeshAuthKey
from hexaqueue_core.ports.mesh import MeshAuthKeyPort


def test_mesh_auth_key_port_abstract_methods() -> None:
    """Verify MeshAuthKeyPort exposes mint_worker_key."""
    assert MeshAuthKeyPort.__abstractmethods__ == frozenset({"mint_worker_key"})


async def test_mesh_auth_key_port_subclass_contract() -> None:
    """Verify concrete subclass can satisfy MeshAuthKeyPort."""

    class _Dummy(MeshAuthKeyPort):
        async def mint_worker_key(
            self,
            *,
            description: str = "hexaqueue-worker",
            tags: Sequence[str] = ("tag:hq-worker",),
            ttl_seconds: int = 3600,
        ) -> MeshAuthKey:
            return MeshAuthKey(
                key=SecretStr("tskey-auth-dummy"),
                key_id="k-dummy",
                tags=tuple(tags),
                description=description,
            )

    minter = _Dummy()
    minted = await minter.mint_worker_key(description="pool-a")
    assert minted.key_id == "k-dummy"
    assert minted.description == "pool-a"
