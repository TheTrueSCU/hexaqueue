"""Unit tests for hexaqueue_core.domain.topology.validation."""

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology.models import (
    ComponentKind,
    LinkTransport,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
)
from hexaqueue_core.domain.topology.validation import validate_topology


def test_validate_topology_accepts_valid_manifest() -> None:
    manifest = TopologyManifest(
        name="prod-oci-gcp",
        nodes=[
            TopologyNode(
                id="oci-ctrl",
                kind=ComponentKind.CONTROLLER,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
            ),
            TopologyNode(
                id="gcp-burst",
                kind=ComponentKind.WORKER_POOL,
                provider=CspProvider.GCP,
                region="us-west4",
                zone="us-west4-a",
                pool_size=0,
                min_nodes=0,
                max_nodes=4,
            ),
        ],
        edges=[
            TopologyEdge(
                source="oci-ctrl",
                target="gcp-burst",
                transport=LinkTransport.TAILSCALE,
            )
        ],
    )
    errors = validate_topology(manifest)
    assert errors == []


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
