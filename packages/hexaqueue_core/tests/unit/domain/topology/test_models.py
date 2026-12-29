"""Unit tests for hexaqueue_core.domain.topology.models."""

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology.models import (
    ComponentKind,
    LinkTransport,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
)


def test_topology_models_display_label_and_providers() -> None:
    ctrl = TopologyNode(
        id="oci-ctrl",
        kind=ComponentKind.CONTROLLER,
        provider=CspProvider.OCI,
        region="us-phoenix-1",
    )
    pool = TopologyNode(
        id="gcp-burst",
        kind=ComponentKind.WORKER_POOL,
        provider=CspProvider.GCP,
        region="us-west4",
        label="GCP Burst Pool",
        transport=LinkTransport.TAILSCALE,
    )
    manifest = TopologyManifest(
        name="prod-oci-gcp",
        nodes=[ctrl, pool],
        edges=[
            TopologyEdge(
                source="oci-ctrl",
                target="gcp-burst",
                transport=LinkTransport.TAILSCALE,
            )
        ],
    )
    assert ctrl.display_label() == "oci-ctrl"
    assert pool.display_label() == "GCP Burst Pool"
    assert manifest.providers() == [CspProvider.GCP, CspProvider.OCI]
