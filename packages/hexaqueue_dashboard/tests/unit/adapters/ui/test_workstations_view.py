"""Unit tests for role-scoped workstation visibility and join-parameter formatting."""

from __future__ import annotations

from hexaqueue_core.domain.rbac import AuthzContext
from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
from hexaqueue_dashboard.adapters.ui.workstations_view import (
    build_workstation_rows,
    filter_visible_workstations,
    format_join_parameters,
)


def _sample_nodes() -> list[NodeTelemetryPulse]:
    return [
        NodeTelemetryPulse(
            worker_id="frank-laptop",
            trust_tier="PERSONAL",
            owner_id="frank",
            memory_total_mb=4096,
            memory_used_mb=1024,
            scratch_total_mb=10240,
            scratch_used_mb=512,
            labels={"pool": "laptop", "max_jobs": "2", "ac_only": "true"},
        ),
        NodeTelemetryPulse(
            worker_id="grace-laptop",
            trust_tier="PERSONAL",
            owner_id="grace",
            memory_total_mb=4096,
            memory_used_mb=1024,
            scratch_total_mb=10240,
            scratch_used_mb=512,
            labels={"pool": "laptop"},
        ),
        NodeTelemetryPulse(
            worker_id="fe-pool-01",
            trust_tier="TEAM",
            team_id="frontend",
            memory_total_mb=8192,
            memory_used_mb=2048,
            scratch_total_mb=20480,
            scratch_used_mb=1024,
            labels={"pool": "team", "team": "frontend", "ocpus": "4"},
        ),
        NodeTelemetryPulse(
            worker_id="be-pool-01",
            trust_tier="TEAM",
            team_id="backend",
            memory_total_mb=8192,
            memory_used_mb=2048,
            scratch_total_mb=20480,
            scratch_used_mb=1024,
            labels={"pool": "team", "team": "backend"},
        ),
        NodeTelemetryPulse(
            worker_id="cloud-shared-01",
            trust_tier="SHARED",
            memory_total_mb=16384,
            memory_used_mb=4096,
            scratch_total_mb=40960,
            scratch_used_mb=2048,
            labels={"pool": "shared"},
        ),
    ]


def test_workstation_visibility_by_role() -> None:
    """Verify user sees own PERSONAL, team_lead adds own TEAM, admin sees all."""
    nodes = _sample_nodes()

    frank_ctx = AuthzContext.from_roles("frank", ["user"], project_ids=["frontend"])
    assert [n.worker_id for n in filter_visible_workstations(nodes, frank_ctx)] == [
        "frank-laptop"
    ]
    frank_rows = build_workstation_rows(nodes, frank_ctx)
    assert frank_rows[0].can_manage is True

    dave_ctx = AuthzContext.from_roles(
        "dave", ["user"], project_ids=["frontend"], lead_team_ids=["frontend"]
    )
    assert [n.worker_id for n in filter_visible_workstations(nodes, dave_ctx)] == [
        "fe-pool-01"
    ]
    dave_rows = build_workstation_rows(nodes, dave_ctx)
    assert dave_rows[0].can_manage is False

    alice_ctx = AuthzContext.from_roles(
        "alice",
        ["user"],
        project_ids=["frontend", "backend"],
        lead_team_ids=["frontend", "backend"],
    )
    assert [n.worker_id for n in filter_visible_workstations(nodes, alice_ctx)] == [
        "be-pool-01",
        "fe-pool-01",
    ]

    bob_ctx = AuthzContext.from_roles("bob", ["admin"])
    assert len(filter_visible_workstations(nodes, bob_ctx)) == 5
    assert all(r.can_manage for r in build_workstation_rows(nodes, bob_ctx))


def test_format_join_parameters_surfaces_diagnostics() -> None:
    """Verify join parameters include tier, owner/team, memory, and registration labels."""
    frank_node = _sample_nodes()[0]
    params = format_join_parameters(frank_node)
    assert params["tier"] == "PERSONAL"
    assert params["owner"] == "frank"
    assert params["memory_mb"] == "4096"
    assert params["max_jobs"] == "2"
    assert params["ac_only"] == "true"
