"""Unit tests for _PresenterCollateralMixin."""

from hexaqueue_cli.adapters.presenter.collateral_views import _PresenterCollateralMixin


def test_collateral_mixin_exposes_methods() -> None:
    """Verify _PresenterCollateralMixin exposes collateral rendering methods."""
    assert hasattr(_PresenterCollateralMixin, "render_collateral_list")
    assert hasattr(_PresenterCollateralMixin, "render_jobs_table")
