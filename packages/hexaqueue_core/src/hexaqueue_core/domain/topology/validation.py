"""Pure structural validation for declarative ``TopologyManifest`` specs.

Notes/Architectural Intent:
    Separates manifest invariant checks from models, diffing, and rendering so
    CLI commands and future manifest parsers share a single fail-closed gate.
"""

from __future__ import annotations

from hexaqueue_core.domain.topology.models import (
    ComponentKind,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
)


def _validate_node_bounds(node: TopologyNode) -> list[str]:
    """Return pool-bound validation errors for a single topology node."""
    errors: list[str] = []
    if (
        node.min_nodes is not None
        and node.max_nodes is not None
        and node.min_nodes > node.max_nodes
    ):
        errors.append(
            f"Node '{node.id}' has min_nodes ({node.min_nodes}) > max_nodes ({node.max_nodes})."
        )
    if (
        node.pool_size is not None
        and node.min_nodes is not None
        and node.pool_size < node.min_nodes
    ):
        errors.append(
            f"Node '{node.id}' has pool_size ({node.pool_size}) < min_nodes ({node.min_nodes})."
        )
    if (
        node.pool_size is not None
        and node.max_nodes is not None
        and node.pool_size > node.max_nodes
    ):
        errors.append(
            f"Node '{node.id}' has pool_size ({node.pool_size}) > max_nodes ({node.max_nodes})."
        )
    return errors


def _validate_edge(edge: TopologyEdge, known_ids: dict[str, TopologyNode]) -> list[str]:
    """Return endpoint validation errors for a single topology edge."""
    errors: list[str] = []
    if edge.source == edge.target:
        errors.append(f"Self-referencing edge on node '{edge.source}'.")
    if edge.source not in known_ids:
        errors.append(f"Edge source '{edge.source}' does not match any declared node.")
    if edge.target not in known_ids:
        errors.append(f"Edge target '{edge.target}' does not match any declared node.")
    return errors


def validate_topology(manifest: TopologyManifest) -> list[str]:
    """Validate structural invariants of a ``TopologyManifest``.

    Args:
        manifest: Parsed ``TopologyManifest`` to validate.

    Returns:
        List of human-readable validation error strings (empty when valid).

    Notes/Architectural Intent:
        Checks duplicate IDs, dangling edge endpoints, controller presence,
        self-edges, and inverted pool bounds before rendering tfvars or diagrams.
    """
    errors: list[str] = []
    seen_ids: dict[str, TopologyNode] = {}
    for node in manifest.nodes:
        if node.id in seen_ids:
            errors.append(f"Duplicate node id '{node.id}'.")
        else:
            seen_ids[node.id] = node
        errors.extend(_validate_node_bounds(node))

    if not manifest.nodes:
        errors.append("Topology manifest must declare at least one node.")
    elif not any(n.kind == ComponentKind.CONTROLLER for n in manifest.nodes):
        errors.append("Topology manifest must declare at least one controller node.")

    for edge in manifest.edges:
        errors.extend(_validate_edge(edge, seen_ids))

    return errors


__all__ = [
    "validate_topology",
]
