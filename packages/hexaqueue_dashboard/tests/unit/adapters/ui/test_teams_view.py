"""Unit tests for Dashboard Teams view row builder (#383)."""

from __future__ import annotations

from hexaqueue_core.domain.rbac import AuthzContext, TeamMembership, TeamSpec
from hexaqueue_dashboard.adapters.ui.teams_view import build_team_summary_rows


def test_build_team_summary_rows_rbac_scoping() -> None:
    """Verify visibility and per-team lead action flags for lead, member, and admin."""
    teams = [
        TeamSpec(team_id="platform", name="Platform", description="Core"),
        TeamSpec(team_id="ml", name="ML", description="Models"),
        TeamSpec(team_id="billing", name="Billing", description="FinOps"),
    ]
    members_by_team = {
        "platform": [
            TeamMembership(team_id="platform", principal_id="alice", role="lead"),
            TeamMembership(team_id="platform", principal_id="bob", role="member"),
        ],
        "ml": [
            TeamMembership(team_id="ml", principal_id="alice", role="member"),
        ],
        "billing": [],
    }

    alice_ctx = AuthzContext.from_roles(
        "alice", {"user"}, project_ids={"ml"}, lead_team_ids={"platform"}
    )
    alice_rows = build_team_summary_rows(teams, members_by_team, alice_ctx)
    assert [r.team_id for r in alice_rows] == ["ml", "platform"]
    by_id = {r.team_id: r for r in alice_rows}
    assert by_id["platform"].user_role == "lead"
    assert by_id["platform"].can_manage_members is True
    assert by_id["platform"].can_delete_team is False
    assert by_id["ml"].user_role == "member"
    assert by_id["ml"].can_manage_members is False

    admin_ctx = AuthzContext.from_roles("admin", {"admin"})
    admin_rows = build_team_summary_rows(teams, members_by_team, admin_ctx)
    assert [r.team_id for r in admin_rows] == ["billing", "ml", "platform"]
    assert all(r.can_manage_members and r.can_delete_team for r in admin_rows)
