"""Unit tests for nicegui_ui sections helpers."""

import pytest
from hexastack_auth.domain.models import Identity

from hexaqueue_core.domain.rbac import AuthzContext
from hexaqueue_dashboard.adapters.nicegui_ui.sections import (
    _TAB_SPECS,
    _apply_role_switch,
    _can_filter_owners,
    resolve_visible_tab_groups,
)
from hexaqueue_dashboard.adapters.ui.state import ConsoleUIState


def test_tab_specs_non_empty() -> None:
    """Verify _TAB_SPECS defines expected dashboard tabs."""
    assert len(_TAB_SPECS) >= 5


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("admin", True),
        ("operator", True),
        ("auditor", True),
        ("team_lead", True),
        ("user", False),
    ],
)
def test_can_filter_owners_permission_gated(role: str, expected: bool) -> None:
    """Verify owner filter visibility matches multi-tenant read permissions."""
    ctx = AuthzContext.from_roles("alice", {role}, active_role=role)
    allowed = _can_filter_owners(ctx)
    assert allowed is expected


def test_apply_role_switch_resets_owner_filter_for_user() -> None:
    """Verify stepping down to user resets owner filter state to ALL."""
    identity = Identity(user_id="alice", roles=frozenset({"admin", "user"}))
    state = ConsoleUIState(active_role="admin")
    state.filters.owner = "bob"
    state.history.owner = "bob"

    _apply_role_switch(identity, state, "user")

    assert state.active_role == "user"
    assert state.filters.owner == "ALL"
    assert state.history.owner == "ALL"


def test_resolve_visible_tab_groups_omits_empty_groups() -> None:
    """Verify purpose-grouped tabs filter by permission and drop empty fieldsets."""
    admin_ctx = AuthzContext.from_roles("alice", {"admin"}, active_role="admin")
    admin_groups = resolve_visible_tab_groups(admin_ctx)
    assert [legend for legend, _ in admin_groups] == [
        "Workloads",
        "Artifacts",
        "Cluster",
        "Organization & Governance",
    ]

    empty_ctx = AuthzContext(
        principal_id="guest", roles=frozenset(), permissions=frozenset()
    )
    assert resolve_visible_tab_groups(empty_ctx) == []

    nodes_only_ctx = AuthzContext(
        principal_id="viewer",
        roles=frozenset(),
        permissions=frozenset({"cluster.topology.read"}),
    )
    nodes_groups = resolve_visible_tab_groups(nodes_only_ctx)
    assert [legend for legend, _ in nodes_groups] == ["Artifacts", "Cluster"]
    assert [spec[0] for spec in nodes_groups[0][1]] == ["images"]
    assert [spec[0] for spec in nodes_groups[1][1]] == ["nodes"]
