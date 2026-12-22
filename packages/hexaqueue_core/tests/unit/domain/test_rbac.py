"""Unit and property tests for canonical RBAC bitmasks, permissions, and CSP redaction."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from hexaqueue_core.domain.rbac import (
    NATIVE_CSP_FIELDS,
    AuthzContext,
    Permission,
    Role,
    compile_role_mask,
    effective_permissions_for_mask,
    normalize_permission,
    redact_native_csp_fields,
    roles_from_mask,
)


def test_role_implications_and_bitmask_compilation() -> None:
    """Verify Role(IntFlag) compilation and implication hierarchy."""
    admin_mask = compile_role_mask(["admin"])
    assert admin_mask & Role.OPERATOR
    assert admin_mask & Role.TEAM_LEAD
    assert admin_mask & Role.FINOPS
    assert admin_mask & Role.AUDITOR
    assert admin_mask & Role.USER
    assert admin_mask & Role.VIEWER

    op_mask = compile_role_mask(["operator"])
    assert op_mask & Role.USER
    assert op_mask & Role.VIEWER
    assert not (op_mask & Role.ADMIN)

    guest_mask = compile_role_mask(["guest"])
    assert guest_mask == Role.NONE
    assert roles_from_mask(guest_mask) == frozenset({"guest"})


def test_active_role_step_down_never_escalates() -> None:
    """Verify active_role filters permissions down and cannot escalate privileges."""
    viewer_ctx = AuthzContext.from_roles("alice", ["viewer"], active_role="admin")
    assert not viewer_ctx.is_elevated
    assert not viewer_ctx.can_inspect_native
    assert viewer_ctx.has_permission(Permission.RUNS_READ_ANY)
    assert not viewer_ctx.has_permission(Permission.NOTIFICATIONS_WRITE)

    admin_as_finops = AuthzContext.from_roles("rjdw", ["admin"], active_role="finops")
    assert admin_as_finops.has_permission(Permission.BILLING_VIEW)
    assert not admin_as_finops.has_permission(Permission.NODES_DRAIN)
    assert not admin_as_finops.can_inspect_native


def test_normalize_legacy_colon_permissions() -> None:
    """Verify legacy colon-delimited permissions normalize to dot-notation."""
    assert normalize_permission("jobs:cancel:any") == "jobs.cancel.any"
    assert normalize_permission("csp.inspect_native") == "csp.inspect_native"
    perms = effective_permissions_for_mask(Role.NONE, ["jobs:cancel:any"])
    assert "jobs.cancel.any" in perms


@given(
    roles=st.lists(
        st.sampled_from(
            [
                "guest",
                "viewer",
                "user",
                "team_lead",
                "finops",
                "auditor",
                "operator",
                "admin",
            ]
        ),
        max_size=4,
    )
)
def test_property_role_mask_monotonic_permissions(roles: list[str]) -> None:
    """Property: compiling roles never produces fewer permissions than any single role."""
    combined_mask = compile_role_mask(roles)
    combined_perms = effective_permissions_for_mask(combined_mask)
    for role_name in roles:
        single_mask = compile_role_mask([role_name])
        single_perms = effective_permissions_for_mask(single_mask)
        assert single_perms.issubset(combined_perms)


def test_redact_native_csp_fields_enforced() -> None:
    """Verify native CSP fields are stripped recursively unless allow_native=True."""
    sample = {
        "node_id": "node-1",
        "provider": "oci",
        "ocid": "ocid1.instance.oc1..secret",
        "subnet_id": "ocid1.subnet.oc1..secret",
        "nested": [{"private_ip": "10.0.0.5", "queue_tier": "standard"}],
    }
    redacted = redact_native_csp_fields(sample, allow_native=False)
    assert isinstance(redacted, dict)
    for field in ("ocid", "subnet_id"):
        assert field not in redacted
    nested = redacted["nested"]
    assert isinstance(nested, list)
    assert isinstance(nested[0], dict)
    assert "private_ip" not in nested[0]
    assert redacted["node_id"] == "node-1"
    assert nested[0]["queue_tier"] == "standard"
    assert NATIVE_CSP_FIELDS

    unredacted = redact_native_csp_fields(sample, allow_native=True)
    assert isinstance(unredacted, dict)
    assert unredacted["ocid"] == "ocid1.instance.oc1..secret"


def test_team_models_and_derived_team_lead_role_bit() -> None:
    """Verify M:N team scoping and automatic Role.TEAM_LEAD bit derivation (#383)."""
    import pytest
    from pydantic import ValidationError

    from hexaqueue_core.domain.rbac import TeamMembership, TeamSpec

    team_a = TeamSpec(team_id="platform", name="Platform")
    assert team_a.team_id == "platform"
    lead_m = TeamMembership(team_id="platform", principal_id="alice", role="lead")
    member_m = TeamMembership(team_id="ml", principal_id="alice", role="member")
    assert lead_m.role == "lead"
    assert member_m.role == "member"

    with pytest.raises(ValidationError):
        TeamMembership.model_validate(
            {"team_id": "platform", "principal_id": "alice", "role": "owner"}
        )

    # Member-only user does NOT derive Role.TEAM_LEAD
    member_ctx = AuthzContext.from_roles("bob", {"user"}, project_ids={"ml"})
    assert member_ctx.has_role_mask(Role.TEAM_LEAD) is False
    assert "team_lead" not in member_ctx.roles
    assert member_ctx.has_team_access("ml") is True
    assert member_ctx.is_team_lead("ml") is False

    # User leading 'platform' and member of 'ml' derives Role.TEAM_LEAD bit
    # while granular is_team_lead checks stay scoped to 'platform'
    alice_ctx = AuthzContext.from_roles(
        "alice",
        {"user"},
        project_ids={"ml"},
        lead_team_ids={"platform"},
    )
    assert alice_ctx.has_role_mask(Role.TEAM_LEAD) is True
    assert "team_lead" in alice_ctx.roles
    assert alice_ctx.project_ids == frozenset({"platform", "ml"})
    assert alice_ctx.lead_team_ids == frozenset({"platform"})
    assert alice_ctx.is_team_lead("platform") is True
    assert alice_ctx.is_team_lead("ml") is False
    assert alice_ctx.has_team_access("platform") is True
    assert alice_ctx.has_team_access("ml") is True
    assert alice_ctx.has_team_access("billing") is False

    # Admin bypass grants access/lead across all teams
    admin_ctx = AuthzContext.from_roles("root-op", {"admin"})
    assert admin_ctx.has_team_access("billing") is True
    assert admin_ctx.is_team_lead("billing") is True
