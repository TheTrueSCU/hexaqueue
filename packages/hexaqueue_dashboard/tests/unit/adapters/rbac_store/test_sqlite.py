"""Unit tests for SqliteRbacPolicyAdapter."""

from pathlib import Path

from hexaqueue_dashboard.adapters.rbac_store.sqlite import SqliteRbacPolicyAdapter
from hexaqueue_dashboard.domain.rbac import RbacPrincipal


def test_sqlite_rbac_adapter_roundtrip(tmp_path: Path) -> None:
    """Verify SqliteRbacPolicyAdapter persists principals."""
    adapter = SqliteRbacPolicyAdapter(db_path=tmp_path / "rbac.db")
    adapter.upsert_principal(
        RbacPrincipal(
            principal_id="u1", hashed_secret="h1", roles=frozenset({"viewer"})
        )
    )
    fetched = adapter.get_principal("u1")
    assert fetched is not None
    assert "viewer" in fetched.roles
