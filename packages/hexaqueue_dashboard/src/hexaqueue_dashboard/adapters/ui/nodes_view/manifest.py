"""Projection of live worker telemetry into declarative ``TopologyManifest`` models.

Notes/Architectural Intent:
    Lives in ``hexaqueue_dashboard`` so ``hexaqueue_core`` never imports
    ``hexaqueue_worker``. Enables desired-vs-live stack drift checks via
    ``diff_topologies``, unified RBAC redaction via ``redact_topology_manifest``,
    and shared rendering via ``render_topology_diagram`` (#181, #182, #314).
"""

from __future__ import annotations

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_core.domain.topology import (
    ComponentKind,
    LinkTransport,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
)
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse

_PROVIDER_MAP: dict[str, CspProvider] = {
    "aws": CspProvider.AWS,
    "azure": CspProvider.AZURE,
    "gcp": CspProvider.GCP,
    "local": CspProvider.LOCAL,
    "oci": CspProvider.OCI,
    "onprem": CspProvider.ONPREM,
}


def _to_csp_provider(provider_key: str) -> CspProvider:
    """Convert normalized lowercase provider key to ``CspProvider`` enum."""
    return _PROVIDER_MAP.get(provider_key.lower(), CspProvider.OCI)


def _append_control_plane(
    manifest_nodes: list[TopologyNode],
    manifest_edges: list[TopologyEdge],
) -> None:
    """Append fixed OCI control-plane, database, and CAS storage nodes."""
    manifest_nodes.extend(
        [
            TopologyNode(
                id="oci-controller",
                kind=ComponentKind.CONTROLLER,
                provider=CspProvider.OCI,
                label="Controller (hexaqueue-server)",
                transport=LinkTransport.PRIVATE_VCN,
            ),
            TopologyNode(
                id="oci-adb",
                kind=ComponentKind.DATABASE,
                provider=CspProvider.OCI,
                label="Oracle ADB (hexaqueue_tp)",
                transport=LinkTransport.PRIVATE_VCN,
            ),
            TopologyNode(
                id="oci-cas",
                kind=ComponentKind.STORAGE_CAS,
                provider=CspProvider.OCI,
                label="Collateral CAS (OCI Bucket)",
                transport=LinkTransport.PRIVATE_VCN,
            ),
        ]
    )
    manifest_edges.extend(
        [
            TopologyEdge(
                source="oci-controller",
                target="oci-adb",
                transport=LinkTransport.PRIVATE_VCN,
                label="mTLS / ADB",
            ),
            TopologyEdge(
                source="oci-controller",
                target="oci-cas",
                transport=LinkTransport.PRIVATE_VCN,
                label="presigned URL",
            ),
        ]
    )


def _append_worker_node(
    manifest_nodes: list[TopologyNode],
    manifest_edges: list[TopologyEdge],
    *,
    node_id: str,
    provider: CspProvider,
    transport: LinkTransport,
    edge_label: str,
    label: str | None = None,
    attributes: dict[str, str | int | float | bool] | None = None,
) -> None:
    """Append a single worker/ghost node and its edge from ``oci-controller``."""
    manifest_nodes.append(
        TopologyNode(
            id=node_id,
            kind=ComponentKind.WORKER_POOL,
            provider=provider,
            label=label or node_id,
            transport=transport,
            attributes=attributes or {},
        )
    )
    manifest_edges.append(
        TopologyEdge(
            source="oci-controller",
            target=node_id,
            transport=transport,
            label=edge_label,
        )
    )


def build_cluster_topology_manifest(
    nodes: list[NodeTelemetryPulse],
    scaling: ClusterScalingSnapshot | None = None,
    *,
    name: str = "live-cluster",
) -> TopologyManifest:
    """Project live worker telemetry and scaling state into a ``TopologyManifest``.

    Args:
        nodes: Active worker ``NodeTelemetryPulse`` records.
        scaling: Optional ``ClusterScalingSnapshot`` supplying desired pool counts.
        name: Logical manifest name (defaults to ``"live-cluster"``).

    Returns:
        Typed ``TopologyManifest`` compatible with ``diff_topologies``,
        ``redact_topology_manifest``, and ``render_topology_diagram``.
    """
    from hexaqueue_dashboard.adapters.ui.nodes_view.topology import (
        _desired_nodes_by_provider,
        _group_topology_nodes,
    )

    baseline_nodes, oci_pool_nodes, other_cloud_pools, local_by_tier = (
        _group_topology_nodes(nodes)
    )
    desired_by_provider = _desired_nodes_by_provider(scaling)
    is_stalled = scaling is not None and scaling.scaling_status == "STALLED"
    ghost_tag = "[STALLED]" if is_stalled else "[PROVISIONING]"

    manifest_nodes: list[TopologyNode] = []
    manifest_edges: list[TopologyEdge] = []
    _append_control_plane(manifest_nodes, manifest_edges)

    for pulse in baseline_nodes:
        _append_worker_node(
            manifest_nodes,
            manifest_edges,
            node_id=pulse.worker_id,
            provider=CspProvider.OCI,
            transport=LinkTransport.LOCAL,
            edge_label="localhost / VCN",
            attributes={"role": "baseline"},
        )

    for pulse in oci_pool_nodes:
        _append_worker_node(
            manifest_nodes,
            manifest_edges,
            node_id=pulse.worker_id,
            provider=CspProvider.OCI,
            transport=LinkTransport.PRIVATE_VCN,
            edge_label="private VCN",
            attributes={"role": "burst"},
        )

    prov_keys = sorted(
        set(other_cloud_pools) | {k for k, v in desired_by_provider.items() if v > 0}
    )
    for prov_key in prov_keys:
        csp = _to_csp_provider(prov_key)
        prov_nodes = sorted(
            other_cloud_pools.get(prov_key, []), key=lambda n: n.worker_id
        )
        live_count = len(oci_pool_nodes) if prov_key == "oci" else len(prov_nodes)
        transport = (
            LinkTransport.PRIVATE_VCN if prov_key == "oci" else LinkTransport.TAILSCALE
        )
        edge_label = "private VCN" if prov_key == "oci" else "Tailscale mesh"

        if prov_key != "oci":
            for pulse in prov_nodes:
                _append_worker_node(
                    manifest_nodes,
                    manifest_edges,
                    node_id=pulse.worker_id,
                    provider=csp,
                    transport=transport,
                    edge_label=edge_label,
                    attributes={"role": "burst"},
                )
                manifest_edges.append(
                    TopologyEdge(
                        source=pulse.worker_id,
                        target="oci-cas",
                        transport=LinkTransport.PUBLIC,
                        label="HTTPS PAR (presigned URL)",
                    )
                )

        missing = max(0, desired_by_provider.get(prov_key, 0) - live_count)
        for idx in range(missing):
            ghost_id = f"{prov_key}-provisioning-{idx + 1}"
            _append_worker_node(
                manifest_nodes,
                manifest_edges,
                node_id=ghost_id,
                provider=csp,
                transport=transport,
                edge_label=edge_label,
                label=f"{ghost_id} {ghost_tag}",
                attributes={"provisioning": True},
            )

    for tier_name, tier_nodes in local_by_tier.items():
        for pulse in sorted(tier_nodes, key=lambda n: n.worker_id):
            _append_worker_node(
                manifest_nodes,
                manifest_edges,
                node_id=pulse.worker_id,
                provider=CspProvider.LOCAL,
                transport=LinkTransport.TAILSCALE,
                edge_label="Tailscale",
                attributes={"role": "workstation", "tier": tier_name},
            )

    return TopologyManifest(name=name, nodes=manifest_nodes, edges=manifest_edges)


__all__ = [
    "build_cluster_topology_manifest",
]
