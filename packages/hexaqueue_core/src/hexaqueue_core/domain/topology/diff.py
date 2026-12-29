"""Deterministic structural diffing between ``TopologyManifest`` instances.

Notes/Architectural Intent:
    Computes sorted node and edge diffs without external dependencies so PR
    preview renderers (Mermaid, SVG, tables) operate on identical diff records.
"""

from __future__ import annotations

from hexaqueue_core.domain.topology.models import (
    TopologyChangeKind,
    TopologyDiff,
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


def diff_topologies(base: TopologyManifest, target: TopologyManifest) -> TopologyDiff:
    """Compute a deterministic structural diff between two manifests.

    Args:
        base: Baseline manifest (e.g. from the PR base branch).
        target: Proposed manifest (e.g. from the PR head branch).

    Returns:
        ``TopologyDiff`` classifying every node and edge as added, modified,
        removed, or unchanged.
    """
    base_nodes = {n.id: n for n in base.nodes}
    target_nodes = {n.id: n for n in target.nodes}
    node_diffs: list[TopologyNodeDiff] = []

    for node_id in sorted(set(base_nodes) | set(target_nodes)):
        before = base_nodes.get(node_id)
        after = target_nodes.get(node_id)
        if before is None and after is not None:
            node_diffs.append(
                TopologyNodeDiff(id=node_id, kind=TopologyChangeKind.ADDED, after=after)
            )
        elif after is None and before is not None:
            node_diffs.append(
                TopologyNodeDiff(
                    id=node_id, kind=TopologyChangeKind.REMOVED, before=before
                )
            )
        elif before is not None and after is not None:
            changed = _changed_node_fields(before, after)
            kind = (
                TopologyChangeKind.MODIFIED if changed else TopologyChangeKind.UNCHANGED
            )
            node_diffs.append(
                TopologyNodeDiff(
                    id=node_id,
                    kind=kind,
                    before=before,
                    after=after,
                    changed_fields=changed,
                )
            )

    base_edges = {(e.source, e.target): e for e in base.edges}
    target_edges = {(e.source, e.target): e for e in target.edges}
    edge_diffs: list[TopologyEdgeDiff] = []

    for source, target_id in sorted(set(base_edges) | set(target_edges)):
        before_e = base_edges.get((source, target_id))
        after_e = target_edges.get((source, target_id))
        if before_e is None and after_e is not None:
            edge_diffs.append(
                TopologyEdgeDiff(
                    source=source,
                    target=target_id,
                    kind=TopologyChangeKind.ADDED,
                    after=after_e,
                )
            )
        elif after_e is None and before_e is not None:
            edge_diffs.append(
                TopologyEdgeDiff(
                    source=source,
                    target=target_id,
                    kind=TopologyChangeKind.REMOVED,
                    before=before_e,
                )
            )
        elif before_e is not None and after_e is not None:
            kind = (
                TopologyChangeKind.UNCHANGED
                if before_e.model_dump() == after_e.model_dump()
                else TopologyChangeKind.MODIFIED
            )
            edge_diffs.append(
                TopologyEdgeDiff(
                    source=source,
                    target=target_id,
                    kind=kind,
                    before=before_e,
                    after=after_e,
                )
            )

    return TopologyDiff(nodes=node_diffs, edges=edge_diffs)


__all__ = [
    "diff_topologies",
]
