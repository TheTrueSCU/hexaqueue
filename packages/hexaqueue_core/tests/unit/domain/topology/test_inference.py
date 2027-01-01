"""Unit tests for pure topology inference of implied nodes and edges."""

from __future__ import annotations

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology import (
    ComponentKind,
    LinkTransport,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
    infer_topology,
)


def _minimal_oci_gcp_manifest() -> TopologyManifest:
    return TopologyManifest(
        name="minimal-oci-gcp",
        nodes=[
            TopologyNode(
                id="oci-ctrl",
                kind=ComponentKind.CONTROLLER,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
            ),
            TopologyNode(
                id="oci-db",
                kind=ComponentKind.DATABASE,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
            ),
            TopologyNode(
                id="oci-cas",
                kind=ComponentKind.STORAGE_CAS,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
            ),
            TopologyNode(
                id="gcp-pool",
                kind=ComponentKind.WORKER_POOL,
                provider=CspProvider.GCP,
                region="us-west4",
            ),
        ],
    )


class TestInferTopology:
    """Tests for unambiguous node/edge auto-plumbing."""

    def test_synthesizes_image_store_and_single_controller_edges(self) -> None:
        """Minimal manifest gains regional image store and implied edges."""
        manifest = _minimal_oci_gcp_manifest()
        inferred = infer_topology(manifest)

        store_nodes = [n for n in inferred.nodes if n.kind == ComponentKind.IMAGE_STORE]
        assert len(store_nodes) == 1
        assert store_nodes[0].id == "gcp-us-west4-images"
        assert store_nodes[0].inferred is True

        pairs = {(e.source, e.target): e for e in inferred.edges}
        assert ("gcp-us-west4-images", "gcp-pool") in pairs
        assert pairs[("oci-ctrl", "oci-db")].transport == LinkTransport.PRIVATE_VCN
        assert pairs[("oci-ctrl", "oci-cas")].transport == LinkTransport.PRIVATE_VCN
        assert pairs[("oci-ctrl", "gcp-pool")].transport == LinkTransport.TAILSCALE
        assert pairs[("oci-ctrl", "gcp-us-west4-images")].label == "manage images"
        assert pairs[("gcp-pool", "oci-cas")].transport == LinkTransport.PUBLIC
        assert all(e.inferred for e in inferred.edges)

    def test_synthesizes_controller_to_secret_store_edge(self) -> None:
        """Single controller automatically links to a single secret_store node."""
        manifest = _minimal_oci_gcp_manifest()
        manifest.nodes.append(
            TopologyNode(
                id="oci-vault",
                kind=ComponentKind.SECRET_STORE,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
            )
        )
        inferred = infer_topology(manifest)
        pairs = {(e.source, e.target): e for e in inferred.edges}
        assert ("oci-ctrl", "oci-vault") in pairs
        assert pairs[("oci-ctrl", "oci-vault")].transport == LinkTransport.PRIVATE_VCN
        assert pairs[("oci-ctrl", "oci-vault")].inferred is True

    def test_respects_explicit_image_store_and_edges(self) -> None:
        """Explicit image_store node and edge are not duplicated."""
        manifest = _minimal_oci_gcp_manifest()
        manifest.nodes.append(
            TopologyNode(
                id="custom-gcp-images",
                kind=ComponentKind.IMAGE_STORE,
                provider=CspProvider.GCP,
                region="us-west4",
            )
        )
        manifest.edges.append(
            TopologyEdge(
                source="custom-gcp-images",
                target="gcp-pool",
                label="custom pin",
            )
        )
        inferred = infer_topology(manifest)

        stores = [n for n in inferred.nodes if n.kind == ComponentKind.IMAGE_STORE]
        assert [s.id for s in stores] == ["custom-gcp-images"]
        matching_edges = [
            e
            for e in inferred.edges
            if e.source == "custom-gcp-images" and e.target == "gcp-pool"
        ]
        assert len(matching_edges) == 1
        assert matching_edges[0].label == "custom pin"
        assert matching_edges[0].inferred is False

    def test_skips_ambiguous_multi_controller_edges(self) -> None:
        """Does not guess controller edges when multiple controllers exist."""
        manifest = _minimal_oci_gcp_manifest()
        manifest.nodes.append(
            TopologyNode(
                id="gcp-ctrl-2",
                kind=ComponentKind.CONTROLLER,
                provider=CspProvider.GCP,
                region="us-west4",
            )
        )
        inferred = infer_topology(manifest)
        controller_edges = [
            e for e in inferred.edges if e.source in {"oci-ctrl", "gcp-ctrl-2"}
        ]
        assert controller_edges == []

    def test_idempotent(self) -> None:
        """Running infer_topology twice yields identical results."""
        manifest = _minimal_oci_gcp_manifest()
        once = infer_topology(manifest)
        twice = infer_topology(once)
        assert twice == once
