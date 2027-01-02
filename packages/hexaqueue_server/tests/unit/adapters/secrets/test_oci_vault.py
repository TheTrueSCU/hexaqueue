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


def test_oci_vault_from_credentials_api_key_and_init_error() -> None:
    """Verify API key config path (key_content, key_file), region override, and init error."""
    fake_oci = MagicMock()
    creds = OciCredentialsConfig(
        use_instance_principals=False,
        tenancy_ocid="ocid1.tenancy.1",
        user_ocid="ocid1.user.1",
        fingerprint="aa:bb:cc",
        region="us-ashburn-1",
        key_content="PRIVATE_KEY",
    )
    with patch(
        "hexaqueue_server.adapters.secrets.oci_vault.optional_dependency",
        return_value=fake_oci,
    ):
        adapter = OciVaultSecretStoreAdapter.from_credentials(
            creds, region="us-phoenix-1"
        )
    assert adapter._region == "us-phoenix-1"
    cfg = fake_oci.secrets.SecretsClient.call_args.kwargs["config"]
    assert cfg["tenancy"] == "ocid1.tenancy.1"
    assert cfg["user"] == "ocid1.user.1"
    assert cfg["fingerprint"] == "aa:bb:cc"
    assert cfg["region"] == "us-phoenix-1"
    assert cfg["key_content"] == "PRIVATE_KEY"

    creds_file = OciCredentialsConfig(
        use_instance_principals=False,
        key_file="/tmp/oci.pem",
    )
    with patch(
        "hexaqueue_server.adapters.secrets.oci_vault.optional_dependency",
        return_value=fake_oci,
    ):
        OciVaultSecretStoreAdapter.from_credentials(creds_file)
    cfg_file = fake_oci.secrets.SecretsClient.call_args.kwargs["config"]
    assert cfg_file["key_file"] == "/tmp/oci.pem"

    fake_oci.secrets.SecretsClient.side_effect = RuntimeError("bad creds")
    with (
        patch(
            "hexaqueue_server.adapters.secrets.oci_vault.optional_dependency",
            return_value=fake_oci,
        ),
        pytest.raises(HexaqueueError, match="Failed to initialize OCI SecretsClient"),
    ):
        OciVaultSecretStoreAdapter.from_credentials(creds_file)
