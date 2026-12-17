"""Unit tests for collateral CQRS contracts."""

from hexaqueue_core.domain.cqrs.collateral import ListCollateralQuery


def test_collateral_contract_smoke() -> None:
    """Verify ListCollateralQuery instantiates cleanly."""
    obj = ListCollateralQuery()
    assert obj is not None
