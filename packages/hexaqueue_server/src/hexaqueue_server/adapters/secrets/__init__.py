"""Secret store adapters for hexaqueue-server."""

from hexaqueue_server.adapters.secrets.oci_vault import OciVaultSecretStoreAdapter

__all__ = [
    "OciVaultSecretStoreAdapter",
]
