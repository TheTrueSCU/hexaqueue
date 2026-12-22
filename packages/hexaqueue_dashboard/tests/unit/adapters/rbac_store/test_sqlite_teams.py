"""Unit tests for SQLite team and M:N membership CRUD (#383)."""

from __future__ import annotations

from pathlib import Path

import pytest

from hexaqueue_core.domain.rbac import TeamMembership, TeamSpec
from hexaqueue_dashboard.adapters.rbac_store.memory import InMemoryRbacPolicyAdapter
from hexaqueue_dashboard.adapters.rbac_store.sqlite import SqliteRbacPolicyAdapter
from hexaqueue_dashboard.domain.rbac import RbacPrincipal


@pytest.mark.parametrize("backend", ["memory", "sqlite_mem", "sqlite_file"])
def test_team_crud_and_multi_team_memberships(backend: str, tmp_path: Path) -> None:
    """Verify M:N team CRUD, role updates, and cascade deletes across stores."""
    if backend == "memory":
        store = InMemoryRbacPolicyAdapter()
    elif backend == "sqlite_mem":
        store = SqliteRbacPolicyAdapter(":memory:")
    else:
        store = SqliteRbacPolicyAdapter(tmp_path / "rbac_teams.sqlite3")

    for pid in ("alice", "bob"):
        store.upsert_principal(
            RbacPrincipal(
                principal_id=pid,
                hashed_secret="hash",
                roles=frozenset({"user"}),
            )
        )

    store.create_team(TeamSpec(team_id="platform", name="Platform"))
    store.create_team(TeamSpec(team_id="ml", name="ML"))
    assert [t.team_id for t in store.list_teams()] == ["ml", "platform"]
    platform = store.get_team("platform")
    assert platform is not None and platform.name == "Platform"

    store.upsert_team_membership(
        TeamMembership(team_id="platform", principal_id="alice", role="lead")
    )
    store.upsert_team_membership(
        TeamMembership(team_id="ml", principal_id="alice", role="member")
    )
    store.upsert_team_membership(
        TeamMembership(team_id="platform", principal_id="bob", role="member")
    )

    alice_teams = store.list_principal_teams("alice")
    assert [(m.team_id, m.role) for m in alice_teams] == [
        ("ml", "member"),
        ("platform", "lead"),
    ]
    plat_members = store.list_team_members("platform")
    assert [(m.principal_id, m.role) for m in plat_members] == [
        ("alice", "lead"),
        ("bob", "member"),
    ]

    # Promote bob to lead
    store.upsert_team_membership(
        TeamMembership(team_id="platform", principal_id="bob", role="lead")
    )
    assert store.remove_team_membership("platform", "alice") is True
    assert [m.principal_id for m in store.list_team_members("platform")] == ["bob"]

    # Cascade delete team
    assert store.delete_team("platform") is True
    assert store.get_team("platform") is None
    assert store.list_team_members("platform") == []
    assert [m.team_id for m in store.list_principal_teams("alice")] == ["ml"]
