"""Shared topology diagram adapters using optional ``diagrams`` / Graphviz.

Notes/Architectural Intent:
    Centralizes provider-native CSP iconography, base64 SVG icon inlining, and
    multi-CSP ``TopologyManifest`` rendering so the operator dashboard and
    ``hq topology plan --diagram`` (#182, #314) share one adapter.
"""

from hexaqueue_core.adapters.topology.diagrams import (
    annotate_svg_accessibility,
    get_csp_icon,
    inline_svg_images,
    known_providers,
    render_topology_diagram,
)

__all__ = [
    "annotate_svg_accessibility",
    "get_csp_icon",
    "inline_svg_images",
    "known_providers",
    "render_topology_diagram",
]
