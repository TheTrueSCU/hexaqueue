"""Pure topology inference helper for implied Hexaqueue nodes and edges.

Notes/Architectural Intent:
    Applies convention-over-configuration to multi-CSP stack manifests:
    synthesizes regional ``image_store`` nodes and unambiguous control/data
    edges (cardinality == 1) while never overriding explicit declarations or
    guessing when multiple controllers, databases, or CAS buckets exist.
"""

from __future__ import annotations

from hexaqueue_core.domain.topology.models import (
    ComponentKind,
    LinkTransport,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
)


def _same_locality(a: TopologyNode, b: TopologyNode) -> bool:
    """Return True when two nodes share the same provider and non-empty region."""
    return a.provider == b.provider and bool(a.region) and a.region == b.region


def _add_edge_if_missing(
    edges: list[TopologyEdge],
    seen_pairs: set[tuple[str, str]],
    source: str,
    target: str,
    *,
    transport: LinkTransport,
    label: str = "",
) -> None:
    """Append an inferred edge if ``(source, target)`` is not already declared."""
    pair = (source, target)
    if pair in seen_pairs:
        return
    seen_pairs.add(pair)
    edges.append(
        TopologyEdge(
            source=source,
            target=target,
            transport=transport,
            label=label,
            inferred=True,
        )
    )


def _synthesize_image_stores(
    nodes: list[TopologyNode],
    edges: list[TopologyEdge],
    seen_pairs: set[tuple[str, str]],
) -> None:
    """Synthesize regional ``image_store`` nodes and edges for worker pools."""
    stores_by_locality: dict[tuple[str, str], TopologyNode] = {
        (n.provider.value, n.region or ""): n
        for n in nodes
        if n.kind == ComponentKind.IMAGE_STORE
    }
    worker_pools = [n for n in nodes if n.kind == ComponentKind.WORKER_POOL]

    for pool in worker_pools:
        loc_key = (pool.provider.value, pool.region or "")
        store = stores_by_locality.get(loc_key)
        if store is None:
            region_slug = (pool.region or "default").replace("_", "-")
            store_id = f"{pool.provider.value.lower()}-{region_slug}-images"
            store = TopologyNode(
                id=store_id,
                kind=ComponentKind.IMAGE_STORE,
                provider=pool.provider,
                region=pool.region,
                label=f"{pool.provider.value} Custom Images",
                transport=LinkTransport.PRIVATE_VCN,
                inferred=True,
            )
            nodes.append(store)
            stores_by_locality[loc_key] = store

        _add_edge_if_missing(
            edges,
            seen_pairs,
            store.id,
            pool.id,
            transport=LinkTransport.PRIVATE_VCN,
            label="pinned image",
        )


def _synthesize_controller_edges(
    nodes: list[TopologyNode],
    edges: list[TopologyEdge],
    seen_pairs: set[tuple[str, str]],
) -> None:
    """Synthesize implied edges when exactly one controller is declared."""
    controllers = [n for n in nodes if n.kind == ComponentKind.CONTROLLER]
    if len(controllers) != 1:
        return
    controller = controllers[0]

    for singleton_kind in (
        ComponentKind.DATABASE,
        ComponentKind.SECRET_STORE,
        ComponentKind.STORAGE_CAS,
        ComponentKind.TELEMETRY,
    ):
        matches = [n for n in nodes if n.kind == singleton_kind]
        if len(matches) == 1:
            target = matches[0]
            transport = (
                LinkTransport.PRIVATE_VCN
                if _same_locality(controller, target)
                else LinkTransport.PUBLIC
            )
            _add_edge_if_missing(
                edges, seen_pairs, controller.id, target.id, transport=transport
            )

    for store in (n for n in nodes if n.kind == ComponentKind.IMAGE_STORE):
        transport = (
            LinkTransport.PRIVATE_VCN
            if _same_locality(controller, store)
            else LinkTransport.PUBLIC
        )
        _add_edge_if_missing(
            edges,
            seen_pairs,
            controller.id,
            store.id,
            transport=transport,
            label="manage images",
        )

    for pool in (n for n in nodes if n.kind == ComponentKind.WORKER_POOL):
        transport = (
            LinkTransport.PRIVATE_VCN
            if _same_locality(controller, pool)
            else LinkTransport.TAILSCALE
        )
        label = "tailscale (UDP 41641)" if transport == LinkTransport.TAILSCALE else ""
        _add_edge_if_missing(
            edges,
            seen_pairs,
            controller.id,
            pool.id,
            transport=transport,
            label=label,
        )


def _synthesize_worker_cas_edges(
    nodes: list[TopologyNode],
    edges: list[TopologyEdge],
    seen_pairs: set[tuple[str, str]],
) -> None:
    """Synthesize ``worker_pool -> storage_cas`` edges when one CAS exists."""
    cas_stores = [n for n in nodes if n.kind == ComponentKind.STORAGE_CAS]
    if len(cas_stores) != 1:
        return
    cas = cas_stores[0]

    for pool in (n for n in nodes if n.kind == ComponentKind.WORKER_POOL):
        same_loc = _same_locality(pool, cas)
        transport = LinkTransport.PRIVATE_VCN if same_loc else LinkTransport.PUBLIC
        label = "" if same_loc else "HTTPS PAR (presigned URL)"
        _add_edge_if_missing(
            edges,
            seen_pairs,
            pool.id,
            cas.id,
            transport=transport,
            label=label,
        )


def infer_topology(manifest: TopologyManifest) -> TopologyManifest:
    """Return a new manifest augmented with unambiguous inferred nodes and edges.

    Args:
        manifest: Input declared ``TopologyManifest``.

    Returns:
        New ``TopologyManifest`` preserving all declared nodes/edges and
        appending synthesized regional ``image_store`` nodes and implied edges
        flagged with ``inferred=True``.

    Notes/Architectural Intent:
        Pure and idempotent: calling ``infer_topology(infer_topology(m))``
        yields the exact same nodes and edges as calling it once.
    """
    nodes = list(manifest.nodes)
    edges = list(manifest.edges)
    seen_pairs = {(e.source, e.target) for e in edges}

    _synthesize_image_stores(nodes, edges, seen_pairs)
    _synthesize_controller_edges(nodes, edges, seen_pairs)
    _synthesize_worker_cas_edges(nodes, edges, seen_pairs)

    return manifest.model_copy(update={"nodes": nodes, "edges": edges})


__all__ = [
    "infer_topology",
]
