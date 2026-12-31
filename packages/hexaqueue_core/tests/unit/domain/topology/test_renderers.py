"""Unit tests for hexaqueue_core.domain.topology.renderers."""

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology.diff import diff_topologies
from hexaqueue_core.domain.topology.models import (
    ComponentKind,
    LinkTransport,
    TopologyChangeKind,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
)
from hexaqueue_core.domain.topology.renderers import (
    DIFF_BADGES,
    DIFF_EDGE_COLORS,
    DIFF_FILL_STROKE,
    PROVIDER_LABELS,
    component_icon_role,
    render_tofu_tfvars,
    render_tofu_tfvars_hcl,
    render_topology_mermaid,
    render_topology_svg,
)


def _sample_manifests() -> tuple[TopologyManifest, TopologyManifest]:
    base = TopologyManifest(
        name="prod-oci",
        nodes=[
            TopologyNode(
                id="oci-ctrl",
                kind=ComponentKind.CONTROLLER,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
                label="Controller",
            ),
        ],
        defaults={"environment": "prod"},
    )
    target = base.model_copy(
        update={
            "name": "prod-oci-gcp",
            "nodes": [
                *base.nodes,
                TopologyNode(
                    id="gcp-burst",
                    kind=ComponentKind.WORKER_POOL,
                    provider=CspProvider.GCP,
                    region="us-west4",
                    zone="us-west4-a",
                    label="GCP Burst Pool",
                    pool_size=0,
                    min_nodes=0,
                    max_nodes=4,
                    machine_type="e2-standard-4",
                    spot=True,
                    transport=LinkTransport.TAILSCALE,
                    attributes={"controller_port": 8000},
                ),
            ],
            "edges": [
                TopologyEdge(
                    source="oci-ctrl",
                    target="gcp-burst",
                    transport=LinkTransport.TAILSCALE,
                    label="tailscale",
                ),
            ],
        }
    )
    return base, target


def test_render_tofu_tfvars_and_hcl() -> None:
    _base, manifest = _sample_manifests()
    gcp_vars = render_tofu_tfvars(manifest, provider=CspProvider.GCP)
    assert gcp_vars["provider"] == "gcp"
    assert gcp_vars["region"] == "us-west4"
    assert gcp_vars["zone"] == "us-west4-a"
    assert gcp_vars["machine_type"] == "e2-standard-4"
    assert gcp_vars["spot"] is True
    assert gcp_vars["initial_target_size"] == 0
    assert gcp_vars["controller_port"] == 8000
    components = gcp_vars["components"]
    assert isinstance(components, dict)
    assert list(components) == ["gcp-burst"]

    hcl = render_tofu_tfvars_hcl(manifest, provider=CspProvider.GCP)
    assert 'region = "us-west4"' in hcl
    assert "spot = true" in hcl
    assert "initial_target_size = 0" in hcl


def test_render_topology_mermaid_with_diff() -> None:
    base, target = _sample_manifests()
    mermaid = render_topology_mermaid(target, diff=diff_topologies(base, target))
    assert "flowchart LR" in mermaid
    assert "subgraph sg_OCI" in mermaid
    assert "subgraph sg_GCP" in mermaid
    assert "GCP Burst Pool (worker_pool) [+]" in mermaid
    assert "class gcp_burst added;" in mermaid
    assert "==>" in mermaid

    removed_mermaid = render_topology_mermaid(base, diff=diff_topologies(target, base))
    assert "class gcp_burst removed;" in removed_mermaid
    assert "-.->" in removed_mermaid


def test_component_icon_role_maps_kinds() -> None:
    assert component_icon_role(ComponentKind.DATABASE) == "database"
    assert component_icon_role(ComponentKind.STORAGE_CAS) == "storage"
    assert component_icon_role(ComponentKind.IMAGE_STORE) == "storage"
    assert component_icon_role(ComponentKind.CONTROLLER) == "compute"
    assert component_icon_role(ComponentKind.WORKER_POOL) == "compute"


def test_implied_diff_styling_and_svg_badge() -> None:
    """Explicit-to-inferred transitions render with the IMPLIED [i] badge and palette."""
    assert DIFF_BADGES[TopologyChangeKind.IMPLIED] == " [i]"
    assert DIFF_EDGE_COLORS[TopologyChangeKind.IMPLIED] == "#0284c7"
    assert DIFF_FILL_STROKE[TopologyChangeKind.IMPLIED] == (
        "#e0f2fe",
        "#0284c7",
        "#0c4a6e",
    )

    _base, explicit = _sample_manifests()
    inferred = explicit.model_copy(
        update={
            "nodes": [
                n.model_copy(update={"inferred": True}) if n.id == "gcp-burst" else n
                for n in explicit.nodes
            ],
            "edges": [e.model_copy(update={"inferred": True}) for e in explicit.edges],
        }
    )
    svg = render_topology_svg(inferred, diff=diff_topologies(explicit, inferred))
    assert "GCP Burst Pool (worker_pool) [i]" in svg
    assert "#e0f2fe" in svg
    assert "#0284c7" in svg
    assert "#0c4a6e" in svg


def test_render_topology_svg_with_diff() -> None:
    base, target = _sample_manifests()
    svg = render_topology_svg(target, diff=diff_topologies(base, target))
    assert "<svg" in svg
    assert 'role="img"' in svg
    assert PROVIDER_LABELS["oci"] in svg
    assert PROVIDER_LABELS["gcp"] in svg
    assert "GCP Burst Pool (worker_pool) [+]" in svg

    removed_svg = render_topology_svg(base, diff=diff_topologies(target, base))
    assert "GCP Burst Pool (worker_pool) [-]" in removed_svg
    assert 'stroke-dasharray="5 3"' in removed_svg
