"""Unit tests for budget CQRS contracts."""

from hexaqueue_core.domain.cqrs.budget import GetTenantBalanceQuery


def test_budget_contract_smoke() -> None:
    """Verify GetTenantBalanceQuery instantiates cleanly."""
    obj = GetTenantBalanceQuery(tenant_id="t1")
    assert obj is not None
