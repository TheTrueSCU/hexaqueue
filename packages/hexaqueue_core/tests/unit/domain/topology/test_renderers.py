"""Unit tests for hexaqueue_core.domain.topology.renderers."""

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology.diff import diff_topologies
from hexaqueue_core.domain.topology.models import (
    ComponentKind,
    LinkTransport,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
)
from hexaqueue_core.domain.topology.renderers import (
    render_tofu_tfvars,
    render_tofu_tfvars_hcl,
    render_topology_mermaid,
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
