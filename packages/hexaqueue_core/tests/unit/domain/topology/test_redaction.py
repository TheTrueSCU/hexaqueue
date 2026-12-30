"""Unit tests for hexaqueue_core.domain.topology.redaction."""

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology import (
    ComponentKind,
    LinkTransport,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
    redact_topology_manifest,
    render_topology_mermaid,
)


def _concrete_manifest() -> TopologyManifest:
    return TopologyManifest(
        name="oci-gcp-poc",
        defaults={"environment": "poc"},
        nodes=[
            TopologyNode(
                id="oci-controller",
                kind=ComponentKind.CONTROLLER,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
                label="Controller (hq-primary-vnic)",
                transport=LinkTransport.TAILSCALE,
            ),
            TopologyNode(
                id="oci-adb",
                kind=ComponentKind.DATABASE,
                provider=CspProvider.OCI,
                region="us-phoenix-1",
                label="Oracle ADB (hexaqueue_tp)",
                transport=LinkTransport.PRIVATE_VCN,
            ),
            TopologyNode(
                id="gcp-spillover",
                kind=ComponentKind.WORKER_POOL,
                provider=CspProvider.GCP,
                region="us-west4",
                zone="us-west4-a",
                label="GCP Spillover MIG",
                machine_type="e2-standard-4",
                spot=True,
                transport=LinkTransport.TAILSCALE,
                attributes={"controller_port": 8000},
            ),
            TopologyNode(
                id="frank-laptop",
                kind=ComponentKind.WORKER_POOL,
                provider=CspProvider.LOCAL,
                label="frank-laptop",
                transport=LinkTransport.TAILSCALE,
                attributes={"tier": "PERSONAL"},
            ),
        ],
        edges=[
            TopologyEdge(
                source="oci-controller",
                target="oci-adb",
                transport=LinkTransport.PRIVATE_VCN,
                label="mTLS / ADB",
            ),
            TopologyEdge(
                source="oci-controller",
                target="gcp-spillover",
                transport=LinkTransport.TAILSCALE,
                label="tailscale (UDP 41641)",
            ),
        ],
    )


def test_redact_topology_manifest_replaces_csp_and_ids() -> None:
    """Verify unauthorized views strip hostnames, regions, shapes, and ports."""
    manifest = _concrete_manifest()
    redacted = redact_topology_manifest(manifest, allow_csp_details=False)

    assert redacted.defaults == {}
    assert all(n.provider == CspProvider.LOCAL for n in redacted.nodes)
    assert all(n.region is None and n.zone is None for n in redacted.nodes)
    assert all(n.machine_type is None and n.attributes == {} for n in redacted.nodes)

    labels = {n.label for n in redacted.nodes}
    assert "Controller" in labels
    assert "Primary Database" in labels
    assert "Worker Pool 1" in labels
    assert "Worker Pool 2" in labels

    mermaid = render_topology_mermaid(redacted)
    for secret in (
        "hq-primary-vnic",
        "hexaqueue_tp",
        "us-phoenix-1",
        "us-west4",
        "e2-standard-4",
        "8000",
        "41641",
        "frank-laptop",
    ):
        assert secret not in mermaid


def test_redact_topology_manifest_allow_csp_details_returns_copy() -> None:
    """Verify authorized views preserve full details as an isolated deep copy."""
    manifest = _concrete_manifest()
    authorized = redact_topology_manifest(manifest, allow_csp_details=True)

    assert authorized == manifest
    assert authorized is not manifest
    authorized.defaults["environment"] = "mutated"
    assert manifest.defaults["environment"] == "poc"
