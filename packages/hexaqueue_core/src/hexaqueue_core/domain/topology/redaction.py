"""Pure RBAC redaction and role-alias projection for topology manifests.

Notes/Architectural Intent:
    Replaces concrete cloud identifiers, hostnames, regions, machine types,
    and custom attributes with deterministic role-based aliases *before*
    rendering (#181, #182, #314). Applying redaction on ``TopologyManifest``
    guarantees Graphviz SVG, PNG, fallback SVG, Mermaid, ``aria-label``, and
    ``<title>`` share one leak-free source of truth.
"""

from __future__ import annotations

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology.models import (
    ComponentKind,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
)

_ROLE_LABELS: dict[ComponentKind, str] = {
    ComponentKind.BASTION: "Bastion",
    ComponentKind.CONTROLLER: "Controller",
    ComponentKind.DATABASE: "Primary Database",
    ComponentKind.IMAGE_STORE: "Image Store",
    ComponentKind.SECRET_STORE: "Secret Store",
    ComponentKind.STORAGE_CAS: "CAS Storage",
    ComponentKind.TELEMETRY: "Telemetry",
    ComponentKind.WORKER_POOL: "Worker Pool",
    ComponentKind.WORKSTATION: "Workstation",
}


def redact_topology_manifest(
    manifest: TopologyManifest,
    *,
    allow_csp_details: bool = False,
) -> TopologyManifest:
    """Return a copy of ``manifest`` with optional CSP/resource redaction.

    Args:
        manifest: Input ``TopologyManifest`` (desired stack or live projection).
        allow_csp_details: When ``True``, returns an unmodified copy for
            authorized operators. When ``False``, replaces concrete resource
            IDs, labels, regions, zones, machine types, and attributes with
            deterministic role-based aliases.

    Returns:
        Redacted (or copied) ``TopologyManifest`` preserving graph topology.

    Notes/Architectural Intent:
        Counts nodes per ``ComponentKind`` in sorted ID order so aliases are
        stable across runs without exposing underlying hostnames or pool IDs.
    """
    if allow_csp_details:
        return manifest.model_copy(deep=True)

    sorted_nodes = sorted(manifest.nodes, key=lambda n: n.id)
    kind_totals: dict[ComponentKind, int] = {}
    for node in sorted_nodes:
        kind_totals[node.kind] = kind_totals.get(node.kind, 0) + 1

    kind_seen: dict[ComponentKind, int] = {}
    id_map: dict[str, str] = {}
    redacted_nodes: list[TopologyNode] = []

    for node in sorted_nodes:
        idx = kind_seen.get(node.kind, 0) + 1
        kind_seen[node.kind] = idx
        role_slug = node.kind.value.replace("_", "-")
        new_id = f"{role_slug}-{idx}"
        id_map[node.id] = new_id

        base_label = _ROLE_LABELS[node.kind]
        label = f"{base_label} {idx}" if kind_totals[node.kind] > 1 else base_label
        redacted_nodes.append(
            TopologyNode(
                id=new_id,
                kind=node.kind,
                provider=CspProvider.LOCAL,
                region=None,
                zone=None,
                label=label,
                pool_size=node.pool_size,
                min_nodes=node.min_nodes,
                max_nodes=node.max_nodes,
                machine_type=None,
                spot=node.spot,
                transport=node.transport,
                attributes={},
            )
        )

    redacted_edges = [
        TopologyEdge(
            source=id_map.get(edge.source, edge.source),
            target=id_map.get(edge.target, edge.target),
            transport=edge.transport,
            label="",
        )
        for edge in manifest.edges
    ]
    return TopologyManifest(
        name=manifest.name,
        version=manifest.version,
        nodes=redacted_nodes,
        edges=redacted_edges,
        defaults={},
    )


__all__ = [
    "redact_topology_manifest",
]
