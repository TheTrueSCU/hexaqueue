"""Unit tests for InMemoryMeshAuthKeyAdapter."""

import pytest

from hexaqueue_core.adapters.mesh.in_memory import InMemoryMeshAuthKeyAdapter
from hexaqueue_core.domain.exceptions import HexaqueueError


async def test_in_memory_mesh_key_minting() -> None:
    """Verify synthetic keys are unique, ephemeral, single-use, and recorded."""
    adapter = InMemoryMeshAuthKeyAdapter()
    k1 = await adapter.mint_worker_key(description="pool-1")
    k2 = await adapter.mint_worker_key(description="pool-2")

    assert k1.key_id != k2.key_id
    assert k1.key.get_secret_value() != k2.key.get_secret_value()
    assert k1.ephemeral is True
    assert k1.reusable is False
    assert k1.preauthorized is True
    assert len(adapter.minted_keys) == 2


async def test_in_memory_mesh_key_validation_errors() -> None:
    """Verify TTL bounds and ACL tag validation raise HexaqueueError."""
    adapter = InMemoryMeshAuthKeyAdapter()
    with pytest.raises(HexaqueueError, match="ttl_seconds"):
        await adapter.mint_worker_key(ttl_seconds=30)
    with pytest.raises(HexaqueueError, match="Invalid mesh key parameters"):
        await adapter.mint_worker_key(tags=("no-prefix",))
