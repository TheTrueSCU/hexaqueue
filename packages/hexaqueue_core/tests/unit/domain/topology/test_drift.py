"""Unit tests for hexaqueue_core.domain.topology.drift."""

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology import (
    CapacityDriftStatus,
    ComponentKind,
    TopologyManifest,
    TopologyNode,
    assess_capacity_drift,
    compare_stack_and_live,
)


def _node(
    node_id: str,
    provider: CspProvider,
    *,
    kind: ComponentKind = ComponentKind.WORKER_POOL,
    min_nodes: int | None = None,
    max_nodes: int | None = None,
    provisioning: bool = False,
) -> TopologyNode:
    return TopologyNode(
        id=node_id,
        kind=kind,
        provider=provider,
        min_nodes=min_nodes,
        max_nodes=max_nodes,
        attributes={"provisioning": True} if provisioning else {},
    )


def test_scale_to_zero_is_within_envelope_and_ignores_ghosts() -> None:
    """Verify 0 live nodes with min_nodes=0 is healthy and ghosts are excluded."""
    deployed = TopologyManifest(
        name="deployed",
        nodes=[
            _node("oci-ctrl", CspProvider.OCI, kind=ComponentKind.CONTROLLER),
            _node("gcp-pool", CspProvider.GCP, min_nodes=0, max_nodes=4),
        ],
    )
    live = TopologyManifest(
        name="live",
        nodes=[
            _node("oci-ctrl", CspProvider.OCI, kind=ComponentKind.CONTROLLER),
            _node("gcp-provisioning-1", CspProvider.GCP, provisioning=True),
        ],
    )

    report = assess_capacity_drift(deployed, live, mode="drift")
    assert report.has_violations is False
    assert len(report.pools) == 1
    assert report.pools[0].provider == CspProvider.GCP
    assert report.pools[0].live_nodes == 0
    assert report.pools[0].status == CapacityDriftStatus.WITHIN_ENVELOPE


def test_compare_stack_and_live_three_way_matrix() -> None:
    """Verify plan diff, deployed drift, and proposed impact classify distinctly."""
    deployed = TopologyManifest(
        name="deployed",
        nodes=[
            _node("oci-pool", CspProvider.OCI, min_nodes=1, max_nodes=2),
            _node("gcp-pool", CspProvider.GCP, min_nodes=0, max_nodes=4),
        ],
    )
    proposed = TopologyManifest(
        name="proposed",
        nodes=[
            _node("oci-pool", CspProvider.OCI, min_nodes=1, max_nodes=1),
        ],
    )
    live = TopologyManifest(
        name="live",
        nodes=[
            _node("oci-w1", CspProvider.OCI),
            _node("oci-w2", CspProvider.OCI),
            _node("gcp-w1", CspProvider.GCP),
            _node("frank-laptop", CspProvider.LOCAL),
        ],
    )

    matrix = compare_stack_and_live(deployed, proposed, live)
    assert matrix.plan_diff.has_changes is True

    drift_by_csp = {p.provider: p for p in matrix.deployed_drift.pools}
    assert drift_by_csp[CspProvider.OCI].status == CapacityDriftStatus.WITHIN_ENVELOPE
    assert drift_by_csp[CspProvider.GCP].status == CapacityDriftStatus.WITHIN_ENVELOPE
    assert (
        drift_by_csp[CspProvider.LOCAL].status
        == CapacityDriftStatus.UNDECLARED_PROVIDER
    )
    assert drift_by_csp[CspProvider.LOCAL].disruptive_drain == 0

    impact_by_csp = {p.provider: p for p in matrix.proposed_impact.pools}
    assert impact_by_csp[CspProvider.OCI].status == CapacityDriftStatus.ABOVE_MAX
    assert impact_by_csp[CspProvider.OCI].disruptive_drain == 1
    assert impact_by_csp[CspProvider.GCP].status == CapacityDriftStatus.REMOVED_PROVIDER
    assert impact_by_csp[CspProvider.GCP].disruptive_drain == 1
    assert (
        impact_by_csp[CspProvider.LOCAL].status == CapacityDriftStatus.REMOVED_PROVIDER
    )
    assert impact_by_csp[CspProvider.LOCAL].disruptive_drain == 1
    assert matrix.proposed_impact.has_violations is True
