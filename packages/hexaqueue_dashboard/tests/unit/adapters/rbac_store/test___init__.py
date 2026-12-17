"""Unit tests for rbac_store package exports."""

from hexaqueue_dashboard.adapters.rbac_store import (
    InMemoryRbacPolicyAdapter,
    OracleAdbRbacPolicyAdapter,
    SqliteRbacPolicyAdapter,
    create_rbac_policy_store,
)


def test_rbac_store_exports() -> None:
    """Verify package exports all RBAC store adapters and factory."""
    assert InMemoryRbacPolicyAdapter is not None
    assert SqliteRbacPolicyAdapter is not None
    assert OracleAdbRbacPolicyAdapter is not None
    assert callable(create_rbac_policy_store)
