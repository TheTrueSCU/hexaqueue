"""Secret store port interface for runtime credential retrieval.

Notes/Architectural Intent:
    Abstracts cloud vaults (OCI Vault, GCP Secret Manager, AWS Secrets Manager,
    Azure Key Vault) behind a minimal async contract returning ``SecretStr`` so
    adapters never persist long-lived secrets in config files or databases.
"""

from abc import ABC, abstractmethod

from pydantic import SecretStr


class SecretStorePort(ABC):
    """Abstract driven port for reading secret values from a managed vault."""

    @abstractmethod
    async def get_secret(self, secret_ref: str) -> SecretStr:
        """Retrieve a secret value by its provider-specific reference or OCID.

        Args:
            secret_ref: Vault secret identifier (e.g. OCI Secret OCID or logical key).

        Returns:
            Secret payload wrapped in ``pydantic.SecretStr``.

        Raises:
            HexaqueueError: If the secret does not exist, cannot be decoded, or
                the backing vault API fails.
        """


__all__ = [
    "SecretStorePort",
]
