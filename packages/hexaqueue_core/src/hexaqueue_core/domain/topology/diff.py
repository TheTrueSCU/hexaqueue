"""Deterministic structural diffing between ``TopologyManifest`` instances.

Notes/Architectural Intent:
    Computes sorted node and edge diffs without external dependencies so PR
    preview renderers (Mermaid, SVG, tables) operate on identical diff records.
    Explicit-to-inferred transitions are classified as ``IMPLIED`` so removing
    redundant YAML boilerplate never looks like a destructive deletion.
"""

from __future__ import annotations

from hexaqueue_core.domain.topology.models import (
    TopologyChangeKind,
    TopologyDiff,
    TopologyEdge,
    TopologyEdgeDiff,
    TopologyManifest,
    TopologyNode,
    TopologyNodeDiff,
)


def _changed_node_fields(before: TopologyNode, after: TopologyNode) -> list[str]:
    """Return sorted field names whose values differ between two nodes."""
    before_dump = before.model_dump()
    after_dump = after.model_dump()
    return sorted(
        key for key in before_dump if before_dump.get(key) != after_dump.get(key)
    )


def _diff_single_node(
    node_id: str,
    before: TopologyNode | None,
    after: TopologyNode | None,
) -> TopologyNodeDiff:
    """Classify the structural change for a single topology node."""
    if before is None:
        return TopologyNodeDiff(id=node_id, kind=TopologyChangeKind.ADDED, after=after)
    if after is None:
        return TopologyNodeDiff(
            id=node_id, kind=TopologyChangeKind.REMOVED, before=before
        )
    changed = _changed_node_fields(before, after)
    if not before.inferred and after.inferred:
        kind = TopologyChangeKind.IMPLIED
    elif changed:
        kind = TopologyChangeKind.MODIFIED
    else:
        kind = TopologyChangeKind.UNCHANGED
    return TopologyNodeDiff(
        id=node_id,
        kind=kind,
        before=before,
        after=after,
        changed_fields=changed,
    )


def _diff_single_edge(
    source: str,
    target_id: str,
    before_e: TopologyEdge | None,
    after_e: TopologyEdge | None,
) -> TopologyEdgeDiff:
    """Classify the structural change for a single directed topology edge."""
    if before_e is None:
        return TopologyEdgeDiff(
            source=source,
            target=target_id,
            kind=TopologyChangeKind.ADDED,
            after=after_e,
        )
    if after_e is None:
        return TopologyEdgeDiff(
            source=source,
            target=target_id,
            kind=TopologyChangeKind.REMOVED,
            before=before_e,
        )
    if not before_e.inferred and after_e.inferred:
        kind = TopologyChangeKind.IMPLIED
    elif before_e.model_dump() == after_e.model_dump():
        kind = TopologyChangeKind.UNCHANGED
    else:
        kind = TopologyChangeKind.MODIFIED
    return TopologyEdgeDiff(
        source=source,
        target=target_id,
        kind=kind,
        before=before_e,
        after=after_e,
    )


def diff_topologies(base: TopologyManifest, target: TopologyManifest) -> TopologyDiff:
    """Compute a deterministic structural diff between two manifests.

    Args:
        base: Baseline manifest (e.g. from the PR base branch).
        target: Proposed manifest (e.g. from the PR head branch).

    Returns:
        ``TopologyDiff`` classifying every node and edge as added, implied,
        modified, removed, or unchanged.
    """
    base_nodes = {n.id: n for n in base.nodes}
    target_nodes = {n.id: n for n in target.nodes}
    node_diffs = [
        _diff_single_node(node_id, base_nodes.get(node_id), target_nodes.get(node_id))
        for node_id in sorted(set(base_nodes) | set(target_nodes))
    ]

    base_edges = {(e.source, e.target): e for e in base.edges}
    target_edges = {(e.source, e.target): e for e in target.edges}
    edge_diffs = [
        _diff_single_edge(
            source,
            target_id,
            base_edges.get((source, target_id)),
            target_edges.get((source, target_id)),
        )
        for source, target_id in sorted(set(base_edges) | set(target_edges))
    ]

    return TopologyDiff(nodes=node_diffs, edges=edge_diffs)


__all__ = [
    "diff_topologies",
]
