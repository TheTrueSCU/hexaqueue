"""Unit tests for hexaqueue_core.adapters.topology.diagrams."""

from __future__ import annotations

import base64
import html
import shutil
from pathlib import Path

import pytest

from hexaqueue_core.adapters.topology.diagrams import (
    annotate_svg_accessibility,
    get_csp_icon,
    inline_svg_images,
    known_providers,
    render_topology_diagram,
)
from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology import (
    ComponentKind,
    LinkTransport,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
    diff_topologies,
)

_HAS_GRAPHVIZ = shutil.which("dot") is not None


def _sample_manifests() -> tuple[TopologyManifest, TopologyManifest]:
    base = TopologyManifest(
        name="poc-oci",
        nodes=[
            TopologyNode(
                id="oci-ctrl",
                kind=ComponentKind.CONTROLLER,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
                label="OCI Controller",
            ),
            TopologyNode(
                id="oci-adb",
                kind=ComponentKind.DATABASE,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
                label="Oracle ADB",
            ),
        ],
        edges=[
            TopologyEdge(
                source="oci-ctrl",
                target="oci-adb",
                transport=LinkTransport.PRIVATE_VCN,
                label="mTLS / ADB",
            )
        ],
    )
    target = base.model_copy(
        update={
            "name": "poc-oci-gcp",
            "nodes": [
                *base.nodes,
                TopologyNode(
                    id="gcp-pool",
                    kind=ComponentKind.WORKER_POOL,
                    provider=CspProvider.GCP,
                    region="us-west4",
                    label="GCP Spillover",
                    transport=LinkTransport.TAILSCALE,
                ),
            ],
            "edges": [
                *base.edges,
                TopologyEdge(
                    source="oci-ctrl",
                    target="gcp-pool",
                    transport=LinkTransport.TAILSCALE,
                    label="Tailscale mesh",
                ),
            ],
        }
    )
    return base, target


def test_known_providers_and_get_csp_icon() -> None:
    """Verify provider lookup and fallback semantics for get_csp_icon."""
    providers = known_providers()
    assert {"oci", "gcp", "aws", "azure", "local"} == providers
    assert get_csp_icon("local", "compute") is not get_csp_icon("oci", "compute")
    assert get_csp_icon("onprem", "compute") is get_csp_icon("local", "compute")
    assert get_csp_icon("gcp", "storage") is not get_csp_icon("oci", "storage")
    assert get_csp_icon("aws", "database") is not get_csp_icon("oci", "database")
    assert get_csp_icon("unknown", "database") is get_csp_icon("oci", "database")
    assert get_csp_icon("unknown", "unknown") is get_csp_icon("oci", "compute")


def test_inline_svg_images_embeds_png_and_preserves_missing(tmp_path: Path) -> None:
    """Verify existing local PNG icons are base64-inlined and missing paths stay intact."""
    icon = tmp_path / "icon.png"
    raw = b"\x89PNG\r\n\x1a\nfake"
    icon.write_bytes(raw)
    missing = tmp_path / "missing.png"

    svg = f'<svg><image xlink:href="{icon}"/><image href="{missing}"/></svg>'
    inlined = inline_svg_images(svg)
    expected_b64 = base64.b64encode(raw).decode("ascii")
    assert f'xlink:href="data:image/png;base64,{expected_b64}"' in inlined
    assert f'href="{missing}"' in inlined


def test_annotate_svg_accessibility_strips_preamble_and_adds_attrs() -> None:
    """Verify XML declaration is stripped and role/aria-label are injected once."""
    raw = '<?xml version="1.0"?><svg width="10" height="10"></svg>'
    annotated = annotate_svg_accessibility(raw, "Test Topology")
    assert annotated.startswith("<svg")
    assert 'role="img"' in annotated
    assert 'aria-label="Test Topology"' in annotated

    already = '<svg role="presentation" aria-label="Custom"></svg>'
    preserved = annotate_svg_accessibility(already, "Ignored")
    assert 'role="presentation"' in preserved
    assert 'aria-label="Custom"' in preserved


@pytest.mark.skipif(not _HAS_GRAPHVIZ, reason="Graphviz 'dot' not installed")
def test_render_topology_diagram_svg_and_png(tmp_path: Path) -> None:
    """Verify shared diagrams renderer emits accessible SVG and PNG artifacts."""
    base, target = _sample_manifests()
    diff = diff_topologies(base, target)
    svg_path = tmp_path / "topology.svg"
    png_path = tmp_path / "topology.png"

    svg = render_topology_diagram(
        target, diff=diff, outformat="svg", output_path=svg_path
    )
    assert isinstance(svg, str)
    decoded = html.unescape(svg)
    assert "<svg" in decoded
    assert 'role="img"' in decoded
    assert "Oracle Cloud (OCI)" in decoded
    assert "Google Cloud (GCP)" in decoded
    assert "GCP Spillover (worker_pool) [+]" in decoded
    assert "Tailscale mesh" in decoded
    assert svg_path.read_text(encoding="utf-8") == svg

    png = render_topology_diagram(
        target, diff=diff, outformat="png", output_path=png_path
    )
    assert isinstance(png, bytes)
    assert png.startswith(b"\x89PNG")
    assert png_path.read_bytes() == png


def test_get_csp_icon_secret_store_all_providers() -> None:
    """Verify every supported CSP maps secret_store to a native vault icon."""
    for provider in ("oci", "gcp", "aws", "azure", "local"):
        icon_cls = get_csp_icon(provider, "secret_store")
        assert icon_cls is not None
        assert icon_cls.__name__ in {
            "Vault",
            "SecretManager",
            "SecretsManager",
            "KeyVaults",
        }


def test_format_node_label_wraps_long_parenthetical() -> None:
    """Long node titles split cleanly onto 3 compact lines."""
    from hexaqueue_core.adapters.topology.diagrams import _format_node_label

    assert (
        _format_node_label("GCP Spillover MIG (AMD64 Spot)", "worker_pool", "")
        == "GCP Spillover MIG\n(AMD64 Spot)\n(worker_pool)"
    )
    assert (
        _format_node_label("GCP Spillover", "worker_pool", " [+]")
        == "GCP Spillover (worker_pool) [+]"
    )
