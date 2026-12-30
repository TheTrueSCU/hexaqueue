"""Unit tests for nodes_view topology helpers."""

from __future__ import annotations

import html
import shutil
from datetime import UTC, datetime

import pytest

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.pool import ClusterScalingSnapshot, InstancePoolState
from hexaqueue_dashboard.adapters.ui.nodes_view.topology import (
    _fallback_topology_svg,
    _resolve_node_provider,
    build_node_metrics_histogram_svg,
    generate_cluster_topology_svg,
    get_csp_icon,
)
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse

_HAS_GRAPHVIZ = shutil.which("dot") is not None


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


def test_build_node_metrics_histogram_svg_empty() -> None:
    """Verify build_node_metrics_histogram_svg handles empty metrics."""
    svg = build_node_metrics_histogram_svg([])
    assert "<svg" in svg


def test_resolve_node_provider_classifies_local_and_csp() -> None:
    """Verify workstation nodes resolve to local and CSP labels map cleanly."""
    ws = _pulse(
        "frank-laptop",
        labels={"workstation": "true"},
        trust_tier="PERSONAL",
    )
    gcp = _pulse("gcp-burst-1", labels={"provider": "gcp"})
    aws = _pulse("aws-burst-1", labels={"csp": "AWS"})
    oci = _pulse("baseline-controller-01")

    assert _resolve_node_provider(ws) == "local"
    assert _resolve_node_provider(gcp) == "gcp"
    assert _resolve_node_provider(aws) == "aws"
    assert _resolve_node_provider(oci) == "oci"
    assert get_csp_icon("local", "compute") is not get_csp_icon("oci", "compute")
    assert get_csp_icon("gcp", "storage") is not get_csp_icon("oci", "storage")
    assert get_csp_icon("aws", "database") is not get_csp_icon("oci", "database")
    assert get_csp_icon("unknown", "database") is get_csp_icon("oci", "database")
    assert get_csp_icon("unknown", "unknown") is get_csp_icon("oci", "compute")


@pytest.mark.skipif(not _HAS_GRAPHVIZ, reason="Graphviz 'dot' not installed")
def test_generate_cluster_topology_svg_groups_oci_and_local() -> None:
    """Verify generated topology SVG groups OCI and Local Workstations separately."""
    nodes = [
        _pulse("baseline-controller-01", trust_tier="SHARED"),
        _pulse(
            "frank-laptop",
            labels={"workstation": "true", "trust_tier": "PERSONAL"},
            trust_tier="PERSONAL",
        ),
    ]
    svg = generate_cluster_topology_svg(nodes, force_refresh=True)
    decoded = html.unescape(svg)
    assert "<svg" in decoded
    assert "Oracle Cloud (OCI)" in decoded
    assert "Local Workstations" in decoded
    assert "baseline-controller-01" in decoded
    assert "frank-laptop" in decoded
    assert "mTLS / ADB" in decoded
    assert "presigned URL" in decoded
    assert "Tailscale" in decoded


@pytest.mark.skipif(not _HAS_GRAPHVIZ, reason="Graphviz 'dot' not installed")
def test_generate_cluster_topology_svg_gcp_provisioning_in_gcp_box() -> None:
    """Verify GCP desired_nodes renders provisioning ghost in the GCP box, not OCI."""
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
                desired_nodes=1,
                current_nodes=0,
            ),
        },
        scaling_status="SCALING_UP",
    )
    svg = generate_cluster_topology_svg(
        [_pulse("baseline-controller-01")],
        scaling=scaling,
        force_refresh=True,
    )
    decoded = html.unescape(svg)
    assert "Google Cloud (GCP) (0/1)" in decoded
    assert "gcp-provisioning-1 [PROVISIONING]" in decoded
    assert "Burst Worker Pool (0/0)" in decoded
    assert "Burst Worker Pool (0/1)" not in decoded
    assert "Tailscale mesh" in decoded


def test_fallback_topology_svg_groups_and_labels_without_graphviz() -> None:
    """Verify fallback SVG preserves CSP grouping, ghosts, and edge labels."""
    nodes = [
        _pulse("baseline-controller-01", trust_tier="SHARED"),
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
                desired_nodes=1,
                current_nodes=0,
            ),
        },
        scaling_status="SCALING_UP",
    )
    decoded = html.unescape(_fallback_topology_svg(nodes, scaling=scaling))
    assert "<svg" in decoded
    assert "Oracle Cloud (OCI)" in decoded
    assert "Local Workstations" in decoded
    assert "baseline-controller-01" in decoded
    assert "frank-laptop" in decoded
    assert "Google Cloud (GCP) (0/1)" in decoded
    assert "gcp-provisioning-1 [PROVISIONING]" in decoded
    assert "Burst Worker Pool (0/0)" in decoded
    assert "Burst Worker Pool (0/1)" not in decoded
    assert "mTLS / ADB" in decoded
    assert "presigned URL" in decoded
    assert "Tailscale" in decoded
    assert "Tailscale mesh" in decoded
