"""OCI Vault secret store adapter backed by ``oci.secrets.SecretsClient``.

Notes/Architectural Intent:
    Implements ``SecretStorePort`` using OCI Instance Principals (default on the
    OCI controller) or explicit API key credentials. All blocking OCI SDK calls
    execute in ``asyncio.to_thread`` and decoded secret payloads are returned
    strictly wrapped in ``pydantic.SecretStr``.
"""

import asyncio
import base64
import binascii
from typing import Any

from pydantic import SecretStr

from hexaqueue_core.domain.credentials import OciCredentialsConfig
from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.ports.secrets import SecretStorePort
from hexaqueue_core.utils.imports import optional_dependency


class OciVaultSecretStoreAdapter(SecretStorePort):
    """Retrieve secrets from Oracle Cloud Infrastructure (OCI) Vault.

    Args:
        secrets_client: Optional injected ``oci.secrets.SecretsClient`` or mock.
        credentials: Optional ``OciCredentialsConfig`` for live SDK initialization.
        region: Optional OCI region override.

    Notes/Architectural Intent:
        Hermetically testable via ``secrets_client`` injection without live OCI
        credentials or network access. Secret values are never logged or embedded
        in raised exception messages.
    """

    def __init__(
        self,
        secrets_client: Any = None,
        credentials: OciCredentialsConfig | None = None,
        region: str | None = None,
    ) -> None:
        self._client = secrets_client
        self._credentials = credentials
        self._region = region

    @classmethod
    def from_credentials(
        cls,
        credentials: OciCredentialsConfig | None = None,
        region: str | None = None,
    ) -> "OciVaultSecretStoreAdapter":
        """Construct an adapter from OCI credentials or Instance Principals.

        Args:
            credentials: Optional OCI credentials configuration. Defaults to
                Instance Principals when omitted.
            region: Optional OCI region override.

        Returns:
            Configured ``OciVaultSecretStoreAdapter``.

        Raises:
            HexaqueueError: If the ``oci`` SDK is missing or client init fails.
        """
        oci_mod = optional_dependency("oci")
        if oci_mod is None:
            msg = (
                "The 'oci' SDK is required for OciVaultSecretStoreAdapter. "
                "Install with optional extra [oci]."
            )
            raise HexaqueueError(msg)

        creds = credentials or OciCredentialsConfig(use_instance_principals=True)
        resolved_region = region or creds.region
        try:
            if creds.use_instance_principals:
                signer = oci_mod.auth.signers.InstancePrincipalsSecurityTokenSigner()
                config: dict[str, Any] = {}
                signer_region = getattr(signer, "region", None)
                if region:
                    target_region: str | None = region
                elif isinstance(signer_region, str) and signer_region.strip():
                    target_region = signer_region.strip()
                else:
                    target_region = creds.region
                if target_region:
                    config["region"] = target_region
                resolved_region = target_region
                client = oci_mod.secrets.SecretsClient(config=config, signer=signer)
            else:
                config = {}
                if creds.tenancy_ocid:
                    config["tenancy"] = creds.tenancy_ocid
                if creds.user_ocid:
                    config["user"] = creds.user_ocid
                if creds.fingerprint:
                    config["fingerprint"] = creds.fingerprint
                if resolved_region:
                    config["region"] = resolved_region
                if creds.key_content is not None:
                    config["key_content"] = creds.key_content.get_secret_value()
                elif creds.key_file:
                    config["key_file"] = creds.key_file
                client = oci_mod.secrets.SecretsClient(config=config)
        except Exception as err:
            msg = f"Failed to initialize OCI SecretsClient: {err}"
            raise HexaqueueError(msg) from err

        return cls(secrets_client=client, credentials=creds, region=resolved_region)

    def _fetch_secret_sync(self, secret_ref: str) -> SecretStr:
        """Synchronously fetch and base64-decode an OCI Vault secret bundle."""
        if self._client is None:
            msg = "OCI SecretsClient is not configured"
            raise HexaqueueError(msg)

        try:
            response = self._client.get_secret_bundle(secret_id=secret_ref)
        except Exception as err:
            msg = f"Failed to retrieve OCI Vault secret '{secret_ref}': {err}"
            raise HexaqueueError(msg) from err

        bundle_data = getattr(response, "data", None)
        content_obj = getattr(bundle_data, "secret_bundle_content", None)
        encoded = getattr(content_obj, "content", None)
        content_type = getattr(content_obj, "content_type", "BASE64")
        if not isinstance(encoded, str) or not encoded.strip():
            msg = f"OCI Vault secret '{secret_ref}' returned empty content"
            raise HexaqueueError(msg)

        if str(content_type).upper() != "BASE64":
            msg = (
                f"Unsupported OCI Vault secret content_type '{content_type}' "
                f"for '{secret_ref}'"
            )
            raise HexaqueueError(msg)

        try:
            decoded_bytes = base64.b64decode(encoded.encode("ascii"), validate=True)
            decoded_text = decoded_bytes.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError) as err:
            msg = f"Failed to decode base64 payload for OCI Vault secret '{secret_ref}'"
            raise HexaqueueError(msg) from err

        return SecretStr(decoded_text)

    async def get_secret(self, secret_ref: str) -> SecretStr:
        """Fetch and decode a secret value from OCI Vault by Secret OCID.

        Args:
            secret_ref: OCI Vault Secret OCID (``ocid1.vaultsecret...``).

        Returns:
            Decoded secret value wrapped in ``SecretStr``.

        Raises:
            HexaqueueError: If ``secret_ref`` is empty, client is unconfigured,
                or OCI Vault lookup/decoding fails.
        """
        ref = secret_ref.strip()
        if not ref:
            msg = "secret_ref cannot be empty"
            raise HexaqueueError(msg)
        return await asyncio.to_thread(self._fetch_secret_sync, ref)


__all__ = [
    "OciVaultSecretStoreAdapter",
]
