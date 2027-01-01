"""In-memory ``SecretStorePort`` adapter for local development and testing.

Notes/Architectural Intent:
    Provides a hermetic vault implementation storing values in ``SecretStr``
    without external network or cloud SDK dependencies.
"""

from collections.abc import Mapping

from pydantic import SecretStr

from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.ports.secrets import SecretStorePort


class InMemorySecretStoreAdapter(SecretStorePort):
    """Hermetic in-memory implementation of ``SecretStorePort``.

    Args:
        secrets: Optional initial mapping of secret reference to value.
    """

    def __init__(self, secrets: Mapping[str, str | SecretStr] | None = None) -> None:
        self._secrets: dict[str, SecretStr] = {}
        if secrets:
            for ref, value in secrets.items():
                self.set_secret(ref, value)

    def set_secret(self, secret_ref: str, value: str | SecretStr) -> None:
        """Store or overwrite a secret in memory.

        Args:
            secret_ref: Logical reference or OCID key.
            value: Secret value as ``str`` or ``SecretStr``.
        """
        self._secrets[secret_ref] = (
            value if isinstance(value, SecretStr) else SecretStr(value)
        )

    async def get_secret(self, secret_ref: str) -> SecretStr:
        """Retrieve a secret value by reference.

        Args:
            secret_ref: Logical reference or OCID key.

        Returns:
            Stored ``SecretStr`` value.

        Raises:
            HexaqueueError: If ``secret_ref`` is blank or not present.
        """
        ref = secret_ref.strip()
        if not ref:
            msg = "secret_ref cannot be empty"
            raise HexaqueueError(msg)
        if ref not in self._secrets:
            msg = f"Secret '{ref}' not found in secret store"
            raise HexaqueueError(msg)
        return self._secrets[ref]


__all__ = [
    "InMemorySecretStoreAdapter",
]
