"""Unit tests for /v1/teams REST API router (#383)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from hexaqueue_core.domain.rbac import TeamMembership, TeamSpec
from hexaqueue_server.adapters.api.app import create_server_app


class _FakeTeamStore:
    """Minimal in-memory fake implementing principal + team CRUD for API tests."""

    def __init__(self) -> None:
        self.principals: dict[str, SimpleNamespace] = {
            pid: SimpleNamespace(
                principal_id=pid,
                roles=frozenset({"admin"} if pid == "admin" else {"user"}),
                permissions=frozenset(),
                is_active=True,
            )
            for pid in ("admin", "alice", "bob", "carol")
        }
        self.teams: dict[str, TeamSpec] = {}
        self.memberships: dict[tuple[str, str], TeamMembership] = {}

    def get_principal(self, principal_id: str) -> SimpleNamespace | None:
        return self.principals.get(principal_id)

    def create_team(self, team: TeamSpec) -> None:
        self.teams[team.team_id] = team

    def get_team(self, team_id: str) -> TeamSpec | None:
        return self.teams.get(team_id)

    def list_teams(self) -> list[TeamSpec]:
        return [self.teams[k] for k in sorted(self.teams)]

    def delete_team(self, team_id: str) -> bool:
        removed = self.teams.pop(team_id, None) is not None
        if removed:
            for k in [key for key in self.memberships if key[0] == team_id]:
                del self.memberships[k]
        return removed

    def upsert_team_membership(self, membership: TeamMembership) -> None:
        if membership.team_id not in self.teams:
            raise KeyError(f"Team '{membership.team_id}' does not exist.")
        if membership.principal_id not in self.principals:
            raise KeyError(f"Principal '{membership.principal_id}' does not exist.")
        self.memberships[(membership.team_id, membership.principal_id)] = membership

    def remove_team_membership(self, team_id: str, principal_id: str) -> bool:
        return self.memberships.pop((team_id, principal_id), None) is not None

    def list_team_members(self, team_id: str) -> list[TeamMembership]:
        return sorted(
            (m for (tid, _), m in self.memberships.items() if tid == team_id),
            key=lambda m: m.principal_id,
        )

    def list_principal_teams(self, principal_id: str) -> list[TeamMembership]:
        return sorted(
            (m for (_, pid), m in self.memberships.items() if pid == principal_id),
            key=lambda m: m.team_id,
        )


def test_teams_router_rbac_and_per_team_lead_scoping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify admin CRUD, derived team_lead management, and cross-team 403 isolation."""
    monkeypatch.setenv("HEXAQUEUE_ADMIN_TOKEN", "secret-admin")
    app = create_server_app()
    app.state.rbac_store = _FakeTeamStore()
    client = TestClient(app)
    admin_hdrs = {
        "X-Hexaqueue-User": "admin",
        "X-Hexaqueue-Elevate": "true",
        "X-Hexaqueue-Admin-Token": "secret-admin",
    }

    # Regular user cannot create teams
    denied = client.post(
        "/v1/teams",
        json={"team_id": "platform", "name": "Platform"},
        headers={"X-Hexaqueue-User": "alice"},
    )
    assert denied.status_code == 403

    # Admin creates two teams
    for tid, name in (("platform", "Platform"), ("ml", "ML")):
        created = client.post(
            "/v1/teams",
            json={"team_id": tid, "name": name},
            headers=admin_hdrs,
        )
        assert created.status_code == 201

    # Admin makes alice lead of platform and member of ml
    assert (
        client.put(
            "/v1/teams/platform/members/alice",
            json={"role": "lead"},
            headers=admin_hdrs,
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/v1/teams/ml/members/alice",
            json={"role": "member"},
            headers=admin_hdrs,
        ).status_code
        == 200
    )

    # Alice can add bob to platform (she leads it), NOT to ml (member only)
    assert (
        client.put(
            "/v1/teams/platform/members/bob",
            json={"role": "member"},
            headers={"X-Hexaqueue-User": "alice"},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/v1/teams/ml/members/bob",
            json={"role": "member"},
            headers={"X-Hexaqueue-User": "alice"},
        ).status_code
        == 403
    )

    # Alice sees both teams she belongs to; carol sees none and gets 403 on details
    alice_teams = client.get("/v1/teams", headers={"X-Hexaqueue-User": "alice"})
    assert alice_teams.status_code == 200
    assert [t["team_id"] for t in alice_teams.json()] == ["ml", "platform"]

    carol_teams = client.get("/v1/teams", headers={"X-Hexaqueue-User": "carol"})
    assert carol_teams.json() == []
    carol_detail = client.get(
        "/v1/teams/platform", headers={"X-Hexaqueue-User": "carol"}
    )
    assert carol_detail.status_code == 403

    # Alice can remove bob from platform
    rm_resp = client.delete(
        "/v1/teams/platform/members/bob",
        headers={"X-Hexaqueue-User": "alice"},
    )
    assert rm_resp.status_code == 200

    # Admin deletes ml
    del_resp = client.delete("/v1/teams/ml", headers=admin_hdrs)
    assert del_resp.status_code == 200
    remaining = client.get("/v1/teams", headers=admin_hdrs)
    assert [t["team_id"] for t in remaining.json()] == ["platform"]


def test_create_server_app_wires_default_rbac_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify standalone create_server_app exposes rbac_store so /v1/teams never returns 503."""
    monkeypatch.delenv("HEXAQUEUE_ORACLE_ADB_DSN", raising=False)
    monkeypatch.delenv("HEXAQUEUE_RBAC_DB_PATH", raising=False)
    monkeypatch.setenv("HEXAQUEUE_ADMIN_TOKEN", "secret-admin")
    app = create_server_app()
    assert getattr(app.state, "rbac_store", None) is not None
    client = TestClient(app)
    resp = client.get(
        "/v1/teams",
        headers={
            "X-Hexaqueue-User": "admin",
            "X-Hexaqueue-Elevate": "true",
            "X-Hexaqueue-Admin-Token": "secret-admin",
        },
    )
    assert resp.status_code == 200
    assert resp.json() == []
