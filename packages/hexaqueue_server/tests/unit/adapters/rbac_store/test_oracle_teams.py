"""Unit tests for _OracleTeamsMixin CRUD operations and error paths."""

from __future__ import annotations

from typing import Any

import pytest

from hexaqueue_core.domain.rbac import TeamMembership, TeamSpec
from hexaqueue_server.adapters.rbac_store.oracle_teams import _OracleTeamsMixin


class _FakeCursor:
    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state
        self._last_row: tuple[Any, ...] | None = None
        self._last_rows: list[tuple[Any, ...]] = []
        self.rowcount = 0

    def execute(self, sql: str, params: Any = None) -> None:
        norm = " ".join(sql.split())
        self.rowcount = 0
        self._last_row = None
        self._last_rows = []
        if norm.startswith("MERGE INTO hxq_teams"):
            self._state["teams"][params["team_id"]] = (
                params["team_id"],
                params["name"],
                params["description"],
                params["created_at"],
            )
        elif norm.startswith("DELETE FROM hxq_team_memberships"):
            tid, pid = params
            before = len(self._state["memberships"])
            self._state["memberships"] = [
                m
                for m in self._state["memberships"]
                if not (m[0] == tid and m[1] == pid)
            ]
            self.rowcount = before - len(self._state["memberships"])
        elif norm.startswith("DELETE FROM hxq_teams WHERE team_id = :1"):
            tid = params[0]
            if tid in self._state["teams"]:
                del self._state["teams"][tid]
                self._state["memberships"] = [
                    m for m in self._state["memberships"] if m[0] != tid
                ]
                self.rowcount = 1
        elif norm.startswith("SELECT id FROM hxq_teams WHERE team_id = :1"):
            tid = params[0]
            if tid in self._state["teams"]:
                self._last_row = (self._state["team_pks"][tid],)
        elif "FROM hxq_teams WHERE team_id = :1" in norm:
            tid = params[0]
            self._last_row = self._state["teams"].get(tid)
        elif "FROM hxq_teams ORDER BY team_id" in norm:
            self._last_rows = [
                self._state["teams"][k] for k in sorted(self._state["teams"])
            ]
        elif norm.startswith("DELETE FROM hxq_teams WHERE team_id = :1"):
            tid = params[0]
            if tid in self._state["teams"]:
                del self._state["teams"][tid]
                self._state["memberships"] = [
                    m for m in self._state["memberships"] if m[0] != tid
                ]
                self.rowcount = 1
        elif norm.startswith(
            "SELECT id FROM hxq_rbac_principals WHERE principal_id = :1"
        ):
            pid = params[0]
            if pid in self._state["principals"]:
                self._last_row = (self._state["principals"][pid],)
        elif norm.startswith("MERGE INTO hxq_team_memberships"):
            tid = self._state["pk_to_team"][params["team_pk"]]
            pid = self._state["pk_to_principal"][params["principal_pk"]]
            self._state["memberships"] = [
                m
                for m in self._state["memberships"]
                if not (m[0] == tid and m[1] == pid)
            ]
            self._state["memberships"].append(
                (tid, pid, params["role"], params["created_at"])
            )
        elif norm.startswith("DELETE FROM hxq_team_memberships"):
            tid, pid = params
            before = len(self._state["memberships"])
            self._state["memberships"] = [
                m
                for m in self._state["memberships"]
                if not (m[0] == tid and m[1] == pid)
            ]
            self.rowcount = before - len(self._state["memberships"])
        elif "WHERE t.team_id = :1" in norm:
            tid = params[0]
            self._last_rows = sorted(
                (m for m in self._state["memberships"] if m[0] == tid),
                key=lambda r: r[1],
            )
        elif "WHERE p.principal_id = :1" in norm:
            pid = params[0]
            self._last_rows = sorted(
                (m for m in self._state["memberships"] if m[1] == pid),
                key=lambda r: r[0],
            )

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._last_row

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._last_rows

    def close(self) -> None:
        return None


class _FakeConn:
    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state
        self.commits = 0

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._state)

    def commit(self) -> None:
        self.commits += 1

    def close(self) -> None:
        return None


class _StubOracleTeams(_OracleTeamsMixin):
    def __init__(self) -> None:
        self.state: dict[str, Any] = {
            "teams": {},
            "team_pks": {"platform": 1, "ml": 2},
            "pk_to_team": {1: "platform", 2: "ml"},
            "principals": {"alice": 10, "bob": 11},
            "pk_to_principal": {10: "alice", 11: "bob"},
            "memberships": [],
        }

    def _connect(self) -> _FakeConn:
        return _FakeConn(self.state)

    def _ensure_schema(self, conn: Any) -> None:
        return None


def test_oracle_teams_mixin_requires_connect_hook() -> None:
    """Verify mixin raises NotImplementedError without subclass hooks."""
    mixin = _OracleTeamsMixin()
    with pytest.raises(NotImplementedError):
        mixin.create_team(TeamSpec(team_id="platform", name="Platform"))
    with pytest.raises(NotImplementedError):
        mixin._ensure_schema(object())


def test_oracle_teams_crud_round_trip_and_errors() -> None:
    """Exercise create/get/list/delete team and membership CRUD paths."""
    store = _StubOracleTeams()
    assert store.get_team("missing") is None
    assert store.list_teams() == []

    store.create_team(TeamSpec(team_id="platform", name="Platform", description="Core"))
    store.create_team(TeamSpec(team_id="ml", name="ML"))
    fetched = store.get_team("platform")
    assert fetched is not None
    assert fetched.name == "Platform"
    assert [t.team_id for t in store.list_teams()] == ["ml", "platform"]

    with pytest.raises(KeyError, match="Team 'ghost' does not exist"):
        store.upsert_team_membership(
            TeamMembership(team_id="ghost", principal_id="alice", role="member")
        )
    with pytest.raises(KeyError, match="Principal 'nobody' does not exist"):
        store.upsert_team_membership(
            TeamMembership(team_id="platform", principal_id="nobody", role="member")
        )

    store.upsert_team_membership(
        TeamMembership(team_id="platform", principal_id="alice", role="lead")
    )
    store.upsert_team_membership(
        TeamMembership(team_id="platform", principal_id="bob", role="member")
    )
    store.upsert_team_membership(
        TeamMembership(team_id="ml", principal_id="alice", role="member")
    )

    members = store.list_team_members("platform")
    assert [(m.principal_id, m.role) for m in members] == [
        ("alice", "lead"),
        ("bob", "member"),
    ]
    alice_teams = store.list_principal_teams("alice")
    assert [m.team_id for m in alice_teams] == ["ml", "platform"]

    assert store.remove_team_membership("platform", "bob") is True
    assert store.remove_team_membership("platform", "bob") is False
    assert store.delete_team("platform") is True
    assert store.delete_team("platform") is False
    assert store.get_team("platform") is None
