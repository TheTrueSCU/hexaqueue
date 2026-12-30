"""Envelope-aware capacity drift and apply-impact diffing for topologies.

Notes/Architectural Intent:
    Elastic worker pools define capacity envelopes (``min_nodes``..``max_nodes``)
    rather than fixed instance counts. Comparing ``live`` telemetry against a
    stack manifest therefore distinguishes three questions:

    1. **Plan diff** (``deployed`` vs. ``proposed``): config/envelope changes.
    2. **Drift report** (``deployed`` vs. ``live``): runtime envelope violations.
    3. **Impact report** (``proposed`` vs. ``live``): disruptive drains/removals.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology.diff import diff_topologies
from hexaqueue_core.domain.topology.models import (
    ComponentKind,
    TopologyDiff,
    TopologyManifest,
    TopologyNode,
)


class CapacityDriftStatus(StrEnum):
    """Classification of live worker count against a stack capacity envelope."""

    ABOVE_MAX = "above_max"
    BELOW_MIN = "below_min"
    REMOVED_PROVIDER = "removed_provider"
    UNDECLARED_PROVIDER = "undeclared_provider"
    WITHIN_ENVELOPE = "within_envelope"


class PoolEnvelopeDrift(BaseModel):
    """Per-provider live worker count compared against declared pool bounds.

    Args:
        provider: Cloud service provider or local tier.
        live_nodes: Count of observed live (non-provisioning) worker nodes.
        min_nodes: Summed lower bound across declared worker pools.
        max_nodes: Summed upper bound across declared worker pools, or ``None``
            when unbounded.
        status: Classification from ``CapacityDriftStatus``.
        disruptive_drain: Number of live nodes exceeding ``max_nodes`` (or all
            live nodes when a provider is removed).
    """

    provider: CspProvider
    live_nodes: int = Field(ge=0)
    min_nodes: int = Field(ge=0)
    max_nodes: int | None = Field(default=None, ge=0)
    status: CapacityDriftStatus
    disruptive_drain: int = Field(default=0, ge=0)


class TopologyDriftReport(BaseModel):
    """Envelope-aware drift or apply-impact comparison against live state.

    Args:
        mode: Comparison perspective (``"drift"`` or ``"impact"``).
        pools: Sorted per-provider envelope comparisons.
        structural_diff: Exact node/edge diff from ``diff_topologies``.
    """

    mode: str = "drift"
    pools: list[PoolEnvelopeDrift] = Field(default_factory=list)
    structural_diff: TopologyDiff

    @property
    def has_violations(self) -> bool:
        """Return ``True`` if any provider violates its declared envelope."""
        return any(
            pool.status != CapacityDriftStatus.WITHIN_ENVELOPE for pool in self.pools
        )


class TopologyComparisonMatrix(BaseModel):
    """Full three-way comparison between deployed stack, proposed stack, and live.

    Args:
        plan_diff: Declarative diff between ``deployed`` and ``proposed`` stacks.
        deployed_drift: Runtime envelope check of ``live`` vs. ``deployed``.
        proposed_impact: Migration impact check of ``live`` vs. ``proposed``.
    """

    plan_diff: TopologyDiff
    deployed_drift: TopologyDriftReport
    proposed_impact: TopologyDriftReport


def _declared_bounds_by_provider(
    manifest: TopologyManifest,
) -> dict[CspProvider, tuple[int, int | None]]:
    """Aggregate ``(min_nodes, max_nodes)`` across worker pools per provider."""
    bounds: dict[CspProvider, tuple[int, int | None]] = {}
    for node in manifest.nodes:
        if node.kind != ComponentKind.WORKER_POOL:
            continue
        cur_min, cur_max = bounds.get(node.provider, (0, 0))
        node_min = node.min_nodes or 0
        next_min = cur_min + node_min
        if cur_max is None or node.max_nodes is None:
            next_max: int | None = None
        else:
            next_max = cur_max + node.max_nodes
        bounds[node.provider] = (next_min, next_max)
    return bounds


def _live_counts_by_provider(manifest: TopologyManifest) -> dict[CspProvider, int]:
    """Count active (non-provisioning) worker nodes per provider in ``manifest``."""
    counts: dict[CspProvider, int] = {}
    for node in manifest.nodes:
        if node.kind != ComponentKind.WORKER_POOL:
            continue
        if _is_provisioning_ghost(node):
            continue
        counts[node.provider] = counts.get(node.provider, 0) + 1
    return counts


def _is_provisioning_ghost(node: TopologyNode) -> bool:
    """Return ``True`` for placeholder nodes still provisioning."""
    return bool(node.attributes.get("provisioning", False))


def _classify_pool(
    provider: CspProvider,
    live_count: int,
    declared: tuple[int, int | None] | None,
    *,
    mode: str,
) -> PoolEnvelopeDrift:
    """Classify one provider's live count against its declared envelope."""
    if declared is None:
        status = (
            CapacityDriftStatus.REMOVED_PROVIDER
            if mode == "impact"
            else CapacityDriftStatus.UNDECLARED_PROVIDER
        )
        return PoolEnvelopeDrift(
            provider=provider,
            live_nodes=live_count,
            min_nodes=0,
            max_nodes=0,
            status=status,
            disruptive_drain=live_count if mode == "impact" else 0,
        )

    min_nodes, max_nodes = declared
    if live_count < min_nodes:
        return PoolEnvelopeDrift(
            provider=provider,
            live_nodes=live_count,
            min_nodes=min_nodes,
            max_nodes=max_nodes,
            status=CapacityDriftStatus.BELOW_MIN,
            disruptive_drain=0,
        )
    if max_nodes is not None and live_count > max_nodes:
        return PoolEnvelopeDrift(
            provider=provider,
            live_nodes=live_count,
            min_nodes=min_nodes,
            max_nodes=max_nodes,
            status=CapacityDriftStatus.ABOVE_MAX,
            disruptive_drain=live_count - max_nodes,
        )
    return PoolEnvelopeDrift(
        provider=provider,
        live_nodes=live_count,
        min_nodes=min_nodes,
        max_nodes=max_nodes,
        status=CapacityDriftStatus.WITHIN_ENVELOPE,
        disruptive_drain=0,
    )


def assess_capacity_drift(
    reference: TopologyManifest,
    live: TopologyManifest,
    *,
    mode: str = "drift",
) -> TopologyDriftReport:
    """Compare live worker counts against a stack manifest's capacity envelope.

    Args:
        reference: Deployed or proposed ``TopologyManifest`` defining envelopes.
        live: Observed cluster state projected into a ``TopologyManifest``.
        mode: ``"drift"`` (deployed vs. live) or ``"impact"`` (proposed vs. live).

    Returns:
        ``TopologyDriftReport`` with per-provider status and structural diff.
    """
    declared = _declared_bounds_by_provider(reference)
    live_counts = _live_counts_by_provider(live)
    providers = sorted(set(declared) | set(live_counts), key=lambda p: p.value)
    pools = [
        _classify_pool(
            provider,
            live_counts.get(provider, 0),
            declared.get(provider),
            mode=mode,
        )
        for provider in providers
    ]
    return TopologyDriftReport(
        mode=mode,
        pools=pools,
        structural_diff=diff_topologies(reference, live),
    )


def compare_stack_and_live(
    deployed: TopologyManifest,
    proposed: TopologyManifest,
    live: TopologyManifest,
) -> TopologyComparisonMatrix:
    """Compute all three stack/live comparisons in one deterministic pass.

    Args:
        deployed: Currently deployed stack manifest.
        proposed: Proposed stack manifest (e.g. from a PR).
        live: Observed live cluster topology manifest.

    Returns:
        ``TopologyComparisonMatrix`` containing ``plan_diff``,
        ``deployed_drift``, and ``proposed_impact``.
    """
    return TopologyComparisonMatrix(
        plan_diff=diff_topologies(deployed, proposed),
        deployed_drift=assess_capacity_drift(deployed, live, mode="drift"),
        proposed_impact=assess_capacity_drift(proposed, live, mode="impact"),
    )


__all__ = [
    "assess_capacity_drift",
    "CapacityDriftStatus",
    "compare_stack_and_live",
    "PoolEnvelopeDrift",
    "TopologyComparisonMatrix",
    "TopologyDriftReport",
]
