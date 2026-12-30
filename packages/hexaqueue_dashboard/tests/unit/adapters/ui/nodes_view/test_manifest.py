"""Unit tests for hexaqueue_dashboard.adapters.ui.nodes_view.manifest."""

from datetime import UTC, datetime

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.pool import ClusterScalingSnapshot, InstancePoolState
from hexaqueue_core.domain.topology import (
    redact_topology_manifest,
    render_topology_mermaid,
    validate_topology,
)
from hexaqueue_dashboard.adapters.ui.nodes_view.manifest import (
    build_cluster_topology_manifest,
)
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse


def _pulse(
    worker_id: str,
    *,
    labels: dict[str, str] | None = None,
    trust_tier: str = "SHARED",
) -> NodeTelemetryPulse:
    return NodeTelemetryPulse(
        worker_id=worker_id,
        timestamp=datetime.now(UTC),
        memory_used_mb=512,
        memory_total_mb=4096,
        scratch_used_mb=128,
        scratch_total_mb=10240,
        labels=labels or {},
        trust_tier=trust_tier,
    )


def test_build_cluster_topology_manifest_projects_live_and_ghosts() -> None:
    """Verify live nodes, CSP ghosts, and local workstations project cleanly."""
    nodes = [
        _pulse("baseline-controller-01", trust_tier="SHARED"),
        _pulse("gcp-worker-1", labels={"provider": "gcp"}),
        _pulse(
            "frank-laptop",
            labels={"workstation": "true", "trust_tier": "PERSONAL"},
            trust_tier="PERSONAL",
        ),
    ]
    scaling = ClusterScalingSnapshot(
        pool_id="oci-pool-1",
        pool_states={
            "oci-pool-1": InstancePoolState(
                pool_id="oci-pool-1",
                provider=CspProvider.OCI,
                min_nodes=0,
                max_nodes=2,
                desired_nodes=0,
                current_nodes=0,
            ),
            "hq-gcp-worker-pool": InstancePoolState(
                pool_id="hq-gcp-worker-pool",
                provider=CspProvider.GCP,
                min_nodes=0,
                max_nodes=2,
                desired_nodes=2,
                current_nodes=1,
            ),
        },
        scaling_status="SCALING_UP",
    )

    manifest = build_cluster_topology_manifest(nodes, scaling=scaling)
    assert validate_topology(manifest) == []

    by_id = {n.id: n for n in manifest.nodes}
    assert by_id["oci-controller"].provider == CspProvider.OCI
    assert by_id["baseline-controller-01"].provider == CspProvider.OCI
    assert by_id["gcp-worker-1"].provider == CspProvider.GCP
    assert by_id["frank-laptop"].provider == CspProvider.LOCAL
    assert by_id["gcp-provisioning-1"].provider == CspProvider.GCP
    assert "[PROVISIONING]" in by_id["gcp-provisioning-1"].label

    adb_sources = {e.source for e in manifest.edges if e.target == "oci-adb"}
    assert adb_sources == {"oci-controller"}
    cas_edges = {
        (e.source, e.target): e.label for e in manifest.edges if e.target == "oci-cas"
    }
    assert ("gcp-worker-1", "oci-cas") in cas_edges
    assert "PAR" in cas_edges[("gcp-worker-1", "oci-cas")]

    redacted = redact_topology_manifest(manifest, allow_csp_details=False)
    mermaid = render_topology_mermaid(redacted)
    assert "frank-laptop" not in mermaid
    assert "hexaqueue_tp" not in mermaid
