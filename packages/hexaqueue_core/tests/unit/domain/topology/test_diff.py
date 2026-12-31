"""Unit and property tests for hexaqueue_core.domain.topology.diff."""

from hypothesis import given, settings
from hypothesis import strategies as st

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


def _oci_manifest() -> TopologyManifest:
    return TopologyManifest(
        name="prod-oci",
        nodes=[
            TopologyNode(
                id="oci-ctrl",
                kind=ComponentKind.CONTROLLER,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
            ),
        ],
    )


def _multicloud_manifest() -> TopologyManifest:
    base = _oci_manifest()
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
                    pool_size=0,
                    min_nodes=0,
                    max_nodes=4,
                ),
            ],
            "edges": [
                TopologyEdge(
                    source="oci-ctrl",
                    target="gcp-burst",
                    transport=LinkTransport.TAILSCALE,
                ),
            ],
        }
    )


def test_diff_topologies_detects_added_modified_removed() -> None:
    base = _oci_manifest()
    target = _multicloud_manifest()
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
    base = _multicloud_manifest()
    updated_edges = [
        e.model_copy(update={"transport": LinkTransport.VPN}) for e in base.edges
    ]
    target = base.model_copy(update={"edges": updated_edges})
    diff = diff_topologies(base, target)
    assert diff.modified_count == 1
    assert diff.edges[0].kind == TopologyChangeKind.MODIFIED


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
    assert diff.implied_count == 0


def test_diff_topologies_marks_explicit_to_inferred_as_implied() -> None:
    """Converting explicit node/edge to inferred classifies both as IMPLIED."""
    explicit_node = TopologyNode(
        id="gcp-us-west4-images",
        kind=ComponentKind.IMAGE_STORE,
        provider=CspProvider.GCP,
        region="us-west4",
        inferred=False,
    )
    explicit_edge = TopologyEdge(
        source="gcp-us-west4-images",
        target="gcp-burst",
        transport=LinkTransport.PRIVATE_VCN,
        inferred=False,
    )
    base = TopologyManifest(name="stack", nodes=[explicit_node], edges=[explicit_edge])
    target = TopologyManifest(
        name="stack",
        nodes=[explicit_node.model_copy(update={"inferred": True})],
        edges=[explicit_edge.model_copy(update={"inferred": True})],
    )
    diff = diff_topologies(base, target)
    assert diff.has_changes is True
    assert diff.implied_count == 2
    assert diff.nodes[0].kind == TopologyChangeKind.IMPLIED
    assert diff.edges[0].kind == TopologyChangeKind.IMPLIED
    assert diff.removed_count == 0
