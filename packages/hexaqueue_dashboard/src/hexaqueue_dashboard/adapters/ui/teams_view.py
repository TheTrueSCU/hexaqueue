"""Dashboard Teams view helpers and NiceGUI rendering (#383).

Notes/Architectural Intent:
    Separates pure RBAC row-building logic (``build_team_summary_rows``) from
    NiceGUI widgets so team visibility, derived ``Role.TEAM_LEAD`` controls,
    and per-team lead scoping are thoroughly unit-tested without a browser.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from hexaqueue_core.domain.rbac import AuthzContext, TeamMembership, TeamSpec


@dataclass(frozen=True)
class TeamSummaryRow:
    """View-model row for the Dashboard Teams management table."""

    team_id: str
    name: str
    description: str
    member_count: int
    lead_ids: tuple[str, ...]
    user_role: str
    can_manage_members: bool
    can_delete_team: bool


def build_team_summary_rows(
    teams: Sequence[TeamSpec],
    members_by_team: Mapping[str, Sequence[TeamMembership]],
    authz_ctx: AuthzContext,
) -> list[TeamSummaryRow]:
    """Build RBAC-filtered team summary rows for ``authz_ctx``.

    Args:
        teams: All team specifications from the RBAC store.
        members_by_team: Mapping of ``team_id`` to its memberships.
        authz_ctx: Compiled ``AuthzContext`` for the active Dashboard user.

    Returns:
        Ordered list of ``TeamSummaryRow`` visible to the active user.
    """
    is_privileged = authz_ctx.is_elevated or "auditor" in authz_ctx.roles
    rows: list[TeamSummaryRow] = []
    for team in sorted(teams, key=lambda t: t.team_id):
        if not is_privileged and not authz_ctx.has_team_access(team.team_id):
            continue
        members = list(members_by_team.get(team.team_id, ()))
        lead_ids = tuple(sorted(m.principal_id for m in members if m.role == "lead"))
        if team.team_id in authz_ctx.lead_team_ids:
            user_role = "lead"
        elif team.team_id in authz_ctx.project_ids:
            user_role = "member"
        elif authz_ctx.is_elevated:
            user_role = "admin"
        else:
            user_role = "viewer"
        rows.append(
            TeamSummaryRow(
                team_id=team.team_id,
                name=team.name,
                description=team.description,
                member_count=len(members),
                lead_ids=lead_ids,
                user_role=user_role,
                can_manage_members=authz_ctx.is_team_lead(team.team_id),
                can_delete_team=authz_ctx.is_elevated,
            )
        )
    return rows


__all__ = [
    "build_team_summary_rows",
    "TeamSummaryRow",
]
