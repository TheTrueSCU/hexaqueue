"""Unit tests for InMemorySecretStoreAdapter."""

import pytest
from pydantic import SecretStr

from hexaqueue_core.adapters.secrets.in_memory import InMemorySecretStoreAdapter
from hexaqueue_core.domain.exceptions import HexaqueueError


async def test_in_memory_secret_store_round_trip() -> None:
    """Verify set/get with both str and SecretStr values."""
    store = InMemorySecretStoreAdapter({"k1": "v1", "k2": SecretStr("v2")})
    store.set_secret("k3", "v3")

    res1 = await store.get_secret("k1")
    res2 = await store.get_secret("k2")
    res3 = await store.get_secret("k3")
    assert res1.get_secret_value() == "v1"
    assert res2.get_secret_value() == "v2"
    assert res3.get_secret_value() == "v3"


async def test_in_memory_secret_store_errors() -> None:
    """Verify blank and missing secret references raise HexaqueueError."""
    store = InMemorySecretStoreAdapter()
    with pytest.raises(HexaqueueError, match="empty"):
        await store.get_secret("   ")
    with pytest.raises(HexaqueueError, match="not found"):
        await store.get_secret("missing")
