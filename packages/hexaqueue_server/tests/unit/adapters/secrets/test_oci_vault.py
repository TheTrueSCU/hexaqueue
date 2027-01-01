"""Unit tests for OciVaultSecretStoreAdapter."""

import base64
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from hexaqueue_core.domain.credentials import OciCredentialsConfig
from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_server.adapters.secrets.oci_vault import OciVaultSecretStoreAdapter


async def test_oci_vault_get_secret_decodes_base64() -> None:
    """Verify valid base64 OCI Vault secret bundle decodes into SecretStr."""
    encoded = base64.b64encode(b"tskey-client-secret-value").decode("ascii")
    client = MagicMock()
    client.get_secret_bundle.return_value = SimpleNamespace(
        data=SimpleNamespace(
            secret_bundle_content=SimpleNamespace(
                content=encoded,
                content_type="BASE64",
            )
        )
    )
    adapter = OciVaultSecretStoreAdapter(secrets_client=client)
    secret = await adapter.get_secret("ocid1.vaultsecret.oc1.phx.abc")
    assert secret.get_secret_value() == "tskey-client-secret-value"
    client.get_secret_bundle.assert_called_once_with(
        secret_id="ocid1.vaultsecret.oc1.phx.abc"
    )


async def test_oci_vault_get_secret_errors() -> None:
    """Verify blank ref, missing client, bad content type, and bad base64 fail closed."""
    unconfigured = OciVaultSecretStoreAdapter()
    with pytest.raises(HexaqueueError, match="empty"):
        await unconfigured.get_secret("  ")
    with pytest.raises(HexaqueueError, match="not configured"):
        await unconfigured.get_secret("ocid1.vaultsecret.1")

    client = MagicMock()
    client.get_secret_bundle.side_effect = RuntimeError("404 NotFound")
    adapter = OciVaultSecretStoreAdapter(secrets_client=client)
    with pytest.raises(HexaqueueError, match="Failed to retrieve OCI Vault secret"):
        await adapter.get_secret("ocid1.vaultsecret.missing")

    client.get_secret_bundle.side_effect = None
    client.get_secret_bundle.return_value = SimpleNamespace(
        data=SimpleNamespace(
            secret_bundle_content=SimpleNamespace(
                content="",
                content_type="BASE64",
            )
        )
    )
    with pytest.raises(HexaqueueError, match="empty content"):
        await adapter.get_secret("ocid1.vaultsecret.empty")

    client.get_secret_bundle.return_value = SimpleNamespace(
        data=SimpleNamespace(
            secret_bundle_content=SimpleNamespace(
                content="abc",
                content_type="PLAINTEXT",
            )
        )
    )
    with pytest.raises(HexaqueueError, match="Unsupported OCI Vault secret"):
        await adapter.get_secret("ocid1.vaultsecret.plain")

    client.get_secret_bundle.return_value = SimpleNamespace(
        data=SimpleNamespace(
            secret_bundle_content=SimpleNamespace(
                content="not-valid-base64!!!",
                content_type="BASE64",
            )
        )
    )
    with pytest.raises(HexaqueueError, match="Failed to decode base64"):
        await adapter.get_secret("ocid1.vaultsecret.badb64")


def test_oci_vault_from_credentials_instance_principals() -> None:
    """Verify from_credentials builds SecretsClient with instance principals."""
    fake_oci = MagicMock()
    signer = SimpleNamespace(region="us-phoenix-1")
    fake_oci.auth.signers.InstancePrincipalsSecurityTokenSigner.return_value = signer

    with patch(
        "hexaqueue_server.adapters.secrets.oci_vault.optional_dependency",
        return_value=fake_oci,
    ):
        adapter = OciVaultSecretStoreAdapter.from_credentials(
            OciCredentialsConfig(use_instance_principals=True)
        )
    assert adapter is not None
    fake_oci.secrets.SecretsClient.assert_called_once_with(
        config={"region": "us-phoenix-1"},
        signer=signer,
    )


def test_oci_vault_from_credentials_missing_sdk() -> None:
    """Verify clear HexaqueueError when oci SDK is not installed."""
    with (
        patch(
            "hexaqueue_server.adapters.secrets.oci_vault.optional_dependency",
            return_value=None,
        ),
        pytest.raises(HexaqueueError, match="oci"),
    ):
        OciVaultSecretStoreAdapter.from_credentials()
