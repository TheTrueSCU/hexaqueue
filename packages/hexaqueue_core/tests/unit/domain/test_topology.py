"""Unit and property tests for hexaqueue_core.domain.topology."""

from hypothesis import given, settings
from hypothesis import strategies as st

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology import (
    ComponentKind,
    LinkTransport,
    TopologyChangeKind,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
    diff_topologies,
    render_tofu_tfvars,
    render_tofu_tfvars_hcl,
    render_topology_mermaid,
    validate_topology,
)


def _sample_oci_manifest() -> TopologyManifest:
    """Build a baseline single-cloud OCI manifest."""
    return TopologyManifest(
        name="prod-oci",
        nodes=[
            TopologyNode(
                id="oci-ctrl",
                kind=ComponentKind.CONTROLLER,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
                label="Controller",
            ),
            TopologyNode(
                id="oci-adb",
                kind=ComponentKind.DATABASE,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
                label="Oracle ADB",
            ),
            TopologyNode(
                id="oci-cas",
                kind=ComponentKind.STORAGE_CAS,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
                label="OCI Object Storage",
            ),
        ],
        edges=[
            TopologyEdge(
                source="oci-ctrl",
                target="oci-adb",
                transport=LinkTransport.PRIVATE_VCN,
            ),
            TopologyEdge(
                source="oci-ctrl",
                target="oci-cas",
                transport=LinkTransport.PRIVATE_VCN,
            ),
        ],
        defaults={"environment": "prod"},
    )


def _sample_multicloud_manifest() -> TopologyManifest:
    """Build a target OCI + GCP spillover manifest."""
    base = _sample_oci_manifest()
    return base.model_copy(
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
                *base.edges,
                TopologyEdge(
                    source="oci-ctrl",
                    target="gcp-burst",
                    transport=LinkTransport.TAILSCALE,
                    label="tailscale",
                ),
            ],
        }
    )


def test_validate_topology_accepts_valid_manifest() -> None:
    manifest = _sample_multicloud_manifest()
    errors = validate_topology(manifest)
    assert errors == []
    providers = manifest.providers()
    assert providers == [CspProvider.GCP, CspProvider.OCI]


def test_validate_topology_catches_structural_errors() -> None:
    empty_errors = validate_topology(TopologyManifest(name="empty"))
    assert len(empty_errors) == 1

    bad = TopologyManifest(
        name="bad",
        nodes=[
            TopologyNode(
                id="pool-a",
                kind=ComponentKind.WORKER_POOL,
                provider=CspProvider.GCP,
                min_nodes=5,
                max_nodes=2,
                pool_size=3,
            ),
            TopologyNode(
                id="pool-a",
                kind=ComponentKind.WORKER_POOL,
                provider=CspProvider.GCP,
            ),
        ],
        edges=[
            TopologyEdge(source="pool-a", target="pool-a"),
            TopologyEdge(source="missing", target="pool-a"),
        ],
    )
    errors = validate_topology(bad)
    assert any("Duplicate node id" in err for err in errors)
    assert any("min_nodes" in err for err in errors)
    assert any("pool_size" in err and "< min_nodes" in err for err in errors)
    assert any("pool_size" in err and "> max_nodes" in err for err in errors)
    assert any("controller" in err for err in errors)
    assert any("Self-referencing" in err for err in errors)
    assert any("Edge source 'missing'" in err for err in errors)


def test_diff_topologies_detects_added_modified_removed() -> None:
    base = _sample_oci_manifest()
    target = _sample_multicloud_manifest()
    added_diff = diff_topologies(base, target)
    assert added_diff.has_changes is True
    assert added_diff.added_count == 2
    assert added_diff.modified_count == 0
    assert added_diff.removed_count == 0

    removed_diff = diff_topologies(target, base)
    assert removed_diff.has_changes is True
    assert removed_diff.removed_count == 2
    assert removed_diff.added_count == 0

    modified_nodes = [
        n.model_copy(update={"pool_size": 2}) if n.id == "gcp-burst" else n
        for n in target.nodes
    ]
    modified_target = target.model_copy(update={"nodes": modified_nodes})
    mod_diff = diff_topologies(target, modified_target)
    assert mod_diff.modified_count == 1
    mod_node = next(n for n in mod_diff.nodes if n.id == "gcp-burst")
    assert mod_node.kind == TopologyChangeKind.MODIFIED
    assert mod_node.changed_fields == ["pool_size"]


def test_diff_topologies_modified_edge() -> None:
    base = _sample_multicloud_manifest()
    updated_edges = [
        e.model_copy(update={"transport": LinkTransport.VPN})
        if e.target == "gcp-burst"
        else e
        for e in base.edges
    ]
    target = base.model_copy(update={"edges": updated_edges})
    diff = diff_topologies(base, target)
    assert diff.modified_count == 1
    edge_diff = next(e for e in diff.edges if e.target == "gcp-burst")
    assert edge_diff.kind == TopologyChangeKind.MODIFIED


def test_render_tofu_tfvars_and_hcl() -> None:
    manifest = _sample_multicloud_manifest()
    gcp_vars = render_tofu_tfvars(manifest, provider=CspProvider.GCP)
    assert gcp_vars["provider"] == "gcp"
    assert gcp_vars["region"] == "us-west4"
    assert gcp_vars["zone"] == "us-west4-a"
    assert gcp_vars["machine_type"] == "e2-standard-4"
    assert gcp_vars["spot"] is True
    assert gcp_vars["initial_target_size"] == 0
    assert gcp_vars["controller_port"] == 8000
    assert list(gcp_vars["components"]) == ["gcp-burst"]

    hcl = render_tofu_tfvars_hcl(manifest, provider=CspProvider.GCP)
    assert 'region = "us-west4"' in hcl
    assert "spot = true" in hcl
    assert "initial_target_size = 0" in hcl


def test_render_topology_mermaid_with_diff() -> None:
    base = _sample_oci_manifest()
    target = _sample_multicloud_manifest()
    diff = diff_topologies(base, target)
    mermaid = render_topology_mermaid(target, diff=diff)
    assert "flowchart LR" in mermaid
    assert "subgraph sg_OCI" in mermaid
    assert "subgraph sg_GCP" in mermaid
    assert "GCP Burst Pool (worker_pool) [+]" in mermaid
    assert "class gcp_burst added;" in mermaid
    assert "==>" in mermaid

    removed_mermaid = render_topology_mermaid(base, diff=diff_topologies(target, base))
    assert "class gcp_burst removed;" in removed_mermaid
    assert "-.->" in removed_mermaid


@settings(max_examples=25)
@given(
    providers=st.lists(
        st.sampled_from(list(CspProvider)),
        min_size=1,
        max_size=6,
    )
)
def test_property_diff_identity_has_no_changes(
    providers: list[CspProvider],
) -> None:
    nodes = [
        TopologyNode(
            id=f"node-{idx}",
            kind=ComponentKind.CONTROLLER if idx == 0 else ComponentKind.WORKER_POOL,
            provider=prov,
        )
        for idx, prov in enumerate(providers)
    ]
    manifest = TopologyManifest(name="prop-stack", nodes=nodes)
    diff = diff_topologies(manifest, manifest)
    assert diff.has_changes is False
    assert diff.added_count == 0
    assert diff.modified_count == 0
    assert diff.removed_count == 0
    mermaid = render_topology_mermaid(manifest, diff=diff)
    assert "flowchart LR" in mermaid
    for node in nodes:
        assert node.id.replace("-", "_") in mermaid
