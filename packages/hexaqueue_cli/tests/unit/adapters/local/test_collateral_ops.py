"""Unit tests for _LocalCollateralMixin."""

from hexaqueue_cli.adapters.local.collateral_ops import _LocalCollateralMixin


def test_local_collateral_mixin_exposes_methods() -> None:
    """Verify _LocalCollateralMixin exposes collateral methods."""
    assert hasattr(_LocalCollateralMixin, "register_collateral")
    assert hasattr(_LocalCollateralMixin, "list_collateral")
