"""Unit tests for hexaqueue_core.adapters.topology package exports."""

from hexaqueue_core.adapters import topology


def test_topology_adapter_exports() -> None:
    """Verify public exports of hexaqueue_core.adapters.topology."""
    expected = {
        "annotate_svg_accessibility",
        "get_csp_icon",
        "inline_svg_images",
        "known_providers",
        "render_topology_diagram",
    }
    assert expected.issubset(set(topology.__all__))
