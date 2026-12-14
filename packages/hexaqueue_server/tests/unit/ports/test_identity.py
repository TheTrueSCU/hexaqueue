"""Unit tests for ExternalIdentityResolverPort contract."""

from hexaqueue_server.ports.identity import ExternalIdentityResolverPort


class _DummyResolver(ExternalIdentityResolverPort):
    def find_principal_by_external_identity(
        self, provider: str, external_id: str
    ) -> str | None:
        if provider == "github" and external_id == "42":
            return "rjdw"
        return None


def test_external_identity_resolver_port_contract() -> None:
    """Verify ExternalIdentityResolverPort subclasses resolve or return None."""
    resolver = _DummyResolver()
    found = resolver.find_principal_by_external_identity("github", "42")
    missing = resolver.find_principal_by_external_identity("github", "99")
    assert found == "rjdw"
    assert missing is None
