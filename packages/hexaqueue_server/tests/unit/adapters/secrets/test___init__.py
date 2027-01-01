"""Unit tests for hexaqueue_server.adapters.secrets exports."""

from hexaqueue_server.adapters import secrets


def test_secrets_exports() -> None:
    """Verify package exports OciVaultSecretStoreAdapter."""
    assert secrets.__all__ == ["OciVaultSecretStoreAdapter"]
