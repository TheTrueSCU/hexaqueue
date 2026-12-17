"""Unit tests for _PresenterClusterMixin."""

from hexaqueue_cli.adapters.presenter.cluster_views import _PresenterClusterMixin


def test_cluster_mixin_exposes_methods() -> None:
    """Verify _PresenterClusterMixin exposes cluster rendering methods."""
    assert hasattr(_PresenterClusterMixin, "render_cluster_stats")
    assert hasattr(_PresenterClusterMixin, "render_nodes_table")
