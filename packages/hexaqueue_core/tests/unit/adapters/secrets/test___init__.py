"""Unit tests for hexaqueue_core.adapters.secrets exports."""

from hexaqueue_core.adapters import secrets


def test_secrets_exports() -> None:
    """Verify package exports InMemorySecretStoreAdapter."""
    assert secrets.__all__ == ["InMemorySecretStoreAdapter"]
