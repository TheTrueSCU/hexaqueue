"""Unit tests for nodes_view notification and scaling helpers."""

from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_dashboard.adapters.ui.nodes_view.notifications import scaling_render_key


def test_scaling_render_key_default_snapshot() -> None:
    """Verify scaling_render_key handles a default ClusterScalingSnapshot."""
    key = scaling_render_key(ClusterScalingSnapshot())
    assert isinstance(key, tuple)
