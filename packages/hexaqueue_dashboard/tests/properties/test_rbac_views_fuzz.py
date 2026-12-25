"""Property-based invariant fuzzing tests for hexaqueue_dashboard RBAC views & models.

Notes/Architectural Intent:
    Verifies strict RBAC visibility, elevation gating, sorting, and parameter
    formatting invariants across randomized teams, memberships, nodes, and
    ``AuthzContext`` combinations for ``build_team_summary_rows``,
    ``filter_visible_workstations``, ``build_workstation_rows``, and
    ``format_join_parameters``, plus dashboard domain model round-trips.
"""

from __future__ import annotations

from typing import Literal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from hexaqueue_core.domain.collateral import CollateralKind, CollateralTier
from hexaqueue_core.domain.rbac import AuthzContext, TeamMembership, TeamSpec
from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
from hexaqueue_dashboard.adapters.ui.teams_view import build_team_summary_rows
from hexaqueue_dashboard.adapters.ui.workstations_view import (
    build_workstation_rows,
    filter_visible_workstations,
    format_join_parameters,
)
from hexaqueue_dashboard.domain.models import (
    DashboardBastionRequest,
    DashboardCollateralRequest,
    DashboardJobAction,
    DashboardOverviewReport,
    DashboardUserSession,
)

_ID_TEXT = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=1, max_size=12
)
_TIERS = st.sampled_from(["PERSONAL", "TEAM", "SHARED", "personal", "team", "shared"])
_ROLES = st.sampled_from(["user", "auditor", "operator", "admin", "team_lead"])


def _authz_strategy() -> st.SearchStrategy[AuthzContext]:
    """Generate randomized AuthzContext instances."""
    return st.builds(
        AuthzContext,
        principal_id=_ID_TEXT,
        roles=st.frozensets(_ROLES, max_size=3),
        project_ids=st.frozensets(_ID_TEXT, max_size=3),
        lead_team_ids=st.frozensets(_ID_TEXT, max_size=3),
        active_role=st.one_of(st.none(), _ROLES),
    )


def _node_strategy() -> st.SearchStrategy[NodeTelemetryPulse]:
    """Generate randomized NodeTelemetryPulse instances."""
    return st.builds(
        NodeTelemetryPulse,
        worker_id=_ID_TEXT,
        trust_tier=_TIERS,
        owner_id=st.one_of(st.none(), _ID_TEXT),
        team_id=st.one_of(st.none(), _ID_TEXT),
        active_jobs=st.integers(min_value=0, max_value=64),
        memory_total_mb=st.integers(min_value=256, max_value=1_048_576),
        labels=st.dictionaries(_ID_TEXT, st.text(max_size=12), max_size=4),
    )


def _membership_role() -> st.SearchStrategy[Literal["lead", "member"]]:
    return st.sampled_from(["lead", "member"])


@given(
    teams=st.lists(
        st.builds(
            TeamSpec,
            team_id=_ID_TEXT,
            name=_ID_TEXT,
            description=st.text(max_size=24),
        ),
        max_size=6,
        unique_by=lambda t: t.team_id,
    ),
    member_entries=st.lists(
        st.tuples(_ID_TEXT, _ID_TEXT, _membership_role()),
        max_size=10,
    ),
    authz_ctx=_authz_strategy(),
)
@settings(max_examples=75)
def test_build_team_summary_rows_rbac_invariants(
    teams: list[TeamSpec],
    member_entries: list[tuple[str, str, Literal["lead", "member"]]],
    authz_ctx: AuthzContext,
) -> None:
    """Team summary rows enforce RBAC visibility, elevation, and lead sorting."""
    members_by_team: dict[str, list[TeamMembership]] = {}
    for team_id, principal_id, role in member_entries:
        members_by_team.setdefault(team_id, []).append(
            TeamMembership(team_id=team_id, principal_id=principal_id, role=role)
        )

    rows = build_team_summary_rows(teams, members_by_team, authz_ctx)
    row_ids = [r.team_id for r in rows]
    assert row_ids == sorted(row_ids)

    is_privileged = authz_ctx.is_elevated or "auditor" in authz_ctx.roles
    expected_ids = sorted(
        t.team_id
        for t in teams
        if is_privileged or authz_ctx.has_team_access(t.team_id)
    )
    assert row_ids == expected_ids

    for row in rows:
        assert row.can_delete_team is authz_ctx.is_elevated
        assert row.can_manage_members is authz_ctx.is_team_lead(row.team_id)
        expected_leads = tuple(
            sorted(
                m.principal_id
                for m in members_by_team.get(row.team_id, ())
                if m.role == "lead"
            )
        )
        assert row.lead_ids == expected_leads
        assert row.member_count == len(members_by_team.get(row.team_id, ()))


@given(
    nodes=st.lists(_node_strategy(), max_size=10, unique_by=lambda n: n.worker_id),
    authz_ctx=_authz_strategy(),
)
@settings(max_examples=75)
def test_workstations_rbac_filtering_and_management_invariants(
    nodes: list[NodeTelemetryPulse],
    authz_ctx: AuthzContext,
) -> None:
    """Non-elevated users only see own PERSONAL or led TEAM workstations."""
    visible = filter_visible_workstations(nodes, authz_ctx)
    visible_ids = [n.worker_id for n in visible]
    assert visible_ids == sorted(visible_ids)

    if authz_ctx.is_elevated:
        assert visible_ids == sorted(n.worker_id for n in nodes)
    else:
        for node in visible:
            tier = (node.trust_tier or "SHARED").strip().upper()
            own_personal = (
                tier == "PERSONAL" and node.owner_id == authz_ctx.principal_id
            )
            led_team = (
                tier == "TEAM"
                and bool(node.team_id)
                and node.team_id in authz_ctx.lead_team_ids
            )
            assert own_personal or led_team

    rows = build_workstation_rows(nodes, authz_ctx)
    assert [r.worker_id for r in rows] == visible_ids
    for row in rows:
        if not authz_ctx.is_elevated:
            expected_manage = (
                row.trust_tier == "PERSONAL" and row.owner_id == authz_ctx.principal_id
            )
            assert row.can_manage is expected_manage
        else:
            assert row.can_manage is True


@given(node=_node_strategy())
def test_format_join_parameters_invariants(node: NodeTelemetryPulse) -> None:
    """format_join_parameters always normalizes tier and omits blank label values."""
    params = format_join_parameters(node)
    expected_tier = (node.trust_tier or "SHARED").strip().upper()
    assert params["tier"] == expected_tier
    assert params["memory_mb"] == str(node.memory_total_mb)
    if node.owner_id:
        assert params["owner"] == node.owner_id
    if node.team_id:
        assert params["team"] == node.team_id
    for key, val in node.labels.items():
        if key in ("tier", "owner", "team", "memory_mb"):
            continue
        if val.strip():
            assert params[key] == val.strip()
        else:
            assert key not in params


@given(
    user_id=_ID_TEXT,
    is_admin=st.booleans(),
    elevated=st.booleans(),
    action=_ID_TEXT,
    cascade=st.booleans(),
    size_bytes=st.integers(min_value=1, max_value=10**12),
    kind=st.sampled_from(list(CollateralKind)),
    tier=st.sampled_from(list(CollateralTier)),
    counts=st.tuples(
        st.integers(min_value=0, max_value=10_000),
        st.integers(min_value=0, max_value=10_000),
        st.integers(min_value=0, max_value=10_000),
        st.integers(min_value=0, max_value=10_000),
    ),
)
def test_dashboard_domain_models_json_round_trip(
    user_id: str,
    is_admin: bool,
    elevated: bool,
    action: str,
    cascade: bool,
    size_bytes: int,
    kind: CollateralKind,
    tier: CollateralTier,
    counts: tuple[int, int, int, int],
) -> None:
    """All dashboard domain models round-trip losslessly through JSON."""
    session = DashboardUserSession(
        user_id=user_id, is_admin=is_admin, elevated=elevated
    )
    assert (
        DashboardUserSession.model_validate_json(session.model_dump_json()) == session
    )

    job_action = DashboardJobAction(action=action, cascade=cascade, elevate=elevated)
    assert (
        DashboardJobAction.model_validate_json(job_action.model_dump_json())
        == job_action
    )

    col_req = DashboardCollateralRequest(
        name=user_id,
        checksum_sha256="a" * 64,
        size_bytes=size_bytes,
        kind=kind,
        tier=tier,
    )
    assert (
        DashboardCollateralRequest.model_validate_json(col_req.model_dump_json())
        == col_req
    )

    bastion = DashboardBastionRequest(node_id=user_id, elevate=elevated)
    assert (
        DashboardBastionRequest.model_validate_json(bastion.model_dump_json())
        == bastion
    )

    total, running, pending, workers = counts
    overview = DashboardOverviewReport(
        total_jobs=total,
        running_jobs=running,
        pending_jobs=pending,
        active_workers=workers,
    )
    assert (
        DashboardOverviewReport.model_validate_json(overview.model_dump_json())
        == overview
    )


@given(size_bytes=st.integers(min_value=-1024, max_value=0))
def test_collateral_request_rejects_non_positive_size(size_bytes: int) -> None:
    """DashboardCollateralRequest strictly rejects zero or negative payload sizes."""
    with pytest.raises(ValidationError):
        DashboardCollateralRequest(
            name="bundle.tar.gz",
            checksum_sha256="a" * 64,
            size_bytes=size_bytes,
        )
