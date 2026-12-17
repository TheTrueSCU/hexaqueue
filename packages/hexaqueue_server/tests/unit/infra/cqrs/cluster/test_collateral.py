"""Unit tests for _CollateralCqrsMixin."""

from hexaqueue_server.infra.cqrs.cluster.collateral import _CollateralCqrsMixin


def test_collateral_cqrs_mixin_exposes_handlers() -> None:
    """Verify _CollateralCqrsMixin exposes collateral handlers."""
    assert hasattr(_CollateralCqrsMixin, "handle_register_collateral")
    assert hasattr(_CollateralCqrsMixin, "handle_list_collateral")
