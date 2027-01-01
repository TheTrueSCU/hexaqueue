"""Unit tests for SecretStorePort ABC."""

from pydantic import SecretStr

from hexaqueue_core.ports.secrets import SecretStorePort


def test_secret_store_port_abstract_methods() -> None:
    """Verify SecretStorePort exposes the minimal get_secret contract."""
    assert SecretStorePort.__abstractmethods__ == frozenset({"get_secret"})


async def test_secret_store_port_subclass_contract() -> None:
    """Verify concrete subclass can satisfy SecretStorePort."""

    class _Dummy(SecretStorePort):
        async def get_secret(self, secret_ref: str) -> SecretStr:
            return SecretStr(f"val:{secret_ref}")

    store = _Dummy()
    secret = await store.get_secret("ocid1.vaultsecret.1")
    assert secret.get_secret_value() == "val:ocid1.vaultsecret.1"
