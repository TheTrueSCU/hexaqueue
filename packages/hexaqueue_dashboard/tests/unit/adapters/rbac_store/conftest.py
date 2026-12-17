"""Shared hermetic Oracle DB-API connection stubs for rbac_store unit tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def make_oracle_rbac_conn_factory() -> tuple[
    Callable[[], Any],
    dict[str, tuple[int, str, str, str, int]],
    dict[str, tuple[int, str]],
    set[tuple[int, int]],
]:
    """Return a fake DB-API connection factory and backing state for principal/role tests."""
    principals: dict[str, tuple[int, str, str, str, int]] = {}
    roles: dict[str, tuple[int, str]] = {}
    links: set[tuple[int, int]] = set()
    seq = {"p": 0, "r": 0}

    class _FakeCursor:
        def __init__(self) -> None:
            self._results: list[Any] = []
            self.rowcount = 0

        def execute(
            self,
            sql: str,
            params: tuple[Any, ...] | dict[str, Any] = (),
        ) -> None:
            norm = " ".join(sql.split()).upper()
            if norm.startswith("CREATE TABLE"):
                return
            if norm.startswith("MERGE INTO HXQ_RBAC_PRINCIPALS"):
                assert isinstance(params, dict)
                pid = params["principal_id"]
                secret = params["hashed_secret"]
                p_json = params["permissions_json"]
                active = params["is_active"]
                if pid in principals:
                    pk = principals[pid][0]
                else:
                    seq["p"] += 1
                    pk = seq["p"]
                principals[pid] = (pk, pid, secret, p_json, active)
                self.rowcount = 1
            elif norm.startswith("MERGE INTO HXQ_RBAC_ROLES"):
                assert isinstance(params, dict)
                rname = params["role_name"]
                if rname not in roles:
                    seq["r"] += 1
                    roles[rname] = (seq["r"], rname)
                self.rowcount = 1
            elif norm.startswith("MERGE INTO HXQ_RBAC_PRINCIPAL_ROLES"):
                assert isinstance(params, dict)
                links.add((int(params["principal_pk"]), int(params["role_pk"])))
                self.rowcount = 1
            elif norm.startswith("SELECT ID FROM HXQ_RBAC_PRINCIPALS"):
                assert isinstance(params, tuple)
                row = principals.get(params[0])
                self._results = [(row[0],)] if row else []
            elif norm.startswith("SELECT ID FROM HXQ_RBAC_ROLES"):
                assert isinstance(params, tuple)
                row = roles.get(params[0])
                self._results = [(row[0],)] if row else []
            elif norm.startswith("SELECT R.ROLE_NAME"):
                assert isinstance(params, tuple)
                pk = int(params[0])
                id_to_name = {v[0]: v[1] for v in roles.values()}
                self._results = [
                    (id_to_name[r_pk],) for p_pk, r_pk in links if p_pk == pk
                ]
            elif "WHERE PRINCIPAL_ID = :1" in norm and norm.startswith("SELECT"):
                assert isinstance(params, tuple)
                row = principals.get(params[0])
                self._results = [row] if row else []
            elif norm.startswith("SELECT ID, PRINCIPAL_ID"):
                self._results = [principals[k] for k in sorted(principals)]
            elif norm.startswith("DELETE FROM HXQ_RBAC_PRINCIPAL_ROLES"):
                assert isinstance(params, tuple)
                pk = int(params[0])
                to_drop = {pair for pair in links if pair[0] == pk}
                links.difference_update(to_drop)
                self.rowcount = len(to_drop)
            elif norm.startswith("DELETE FROM HXQ_RBAC_PRINCIPALS"):
                assert isinstance(params, tuple)
                removed = principals.pop(params[0], None)
                if removed is not None:
                    to_drop = {pair for pair in links if pair[0] == removed[0]}
                    links.difference_update(to_drop)
                    self.rowcount = 1
                else:
                    self.rowcount = 0

        def fetchone(self) -> Any:
            return self._results[0] if self._results else None

        def fetchall(self) -> list[Any]:
            return list(self._results)

        def close(self) -> None:
            return None

    class _FakeConn:
        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

        def commit(self) -> None:
            return None

        def close(self) -> None:
            return None

    return _FakeConn, principals, roles, links


def make_oracle_tokens_conn_factory() -> Callable[[], Any]:
    """Return a fake DB-API connection factory for Oracle tokens/audit/sessions/ext-id tests."""
    principals = {"u1": (1, "u1", "hash", "[]", 1)}
    tokens: list[tuple[Any, ...]] = []
    audits: list[tuple[Any, ...]] = []
    sessions: list[tuple[Any, ...]] = []
    ext_links: list[dict[str, Any]] = []

    class _FakeCursor:
        def __init__(self) -> None:
            self._rows: list[Any] = []
            self.rowcount = 0

        def execute(
            self,
            sql: str,
            params: tuple[Any, ...] | dict[str, Any] = (),
        ) -> None:
            norm = " ".join(sql.split()).upper()
            if norm.startswith("CREATE TABLE"):
                return
            if norm.startswith("SELECT ID FROM HXQ_RBAC_PRINCIPALS"):
                assert isinstance(params, tuple)
                row = principals.get(params[0])
                self._rows = [(row[0],)] if row is not None else []
            elif "SELECT P.PRINCIPAL_ID FROM HXQ_PRINCIPAL_EXTERNAL_IDENTITIES" in norm:
                assert isinstance(params, tuple)
                self._rows = [
                    ("u1",)
                    for e in ext_links
                    if e["provider"] == params[0] and e["external_id"] == params[1]
                ]
            elif norm.startswith("MERGE INTO HXQ_PRINCIPAL_EXTERNAL_IDENTITIES"):
                assert isinstance(params, dict)
                ext_links.append(dict(params))
                self.rowcount = 1
            elif norm.startswith("DELETE FROM HXQ_PRINCIPAL_EXTERNAL_IDENTITIES"):
                assert isinstance(params, tuple)
                before = len(ext_links)
                ext_links[:] = [e for e in ext_links if e["provider"] != params[1]]
                self.rowcount = before - len(ext_links)
            elif "SELECT P.ID, P.PRINCIPAL_ID" in norm:
                self._rows = [principals["u1"]]
            elif "FROM HXQ_PRINCIPAL_EXTERNAL_IDENTITIES" in norm:
                self._rows = [
                    (
                        "u1",
                        e["provider"],
                        e["external_id"],
                        e["external_login"],
                        e["linked_at"],
                    )
                    for e in ext_links
                ]
            elif "FROM HXQ_RBAC_ROLES R" in norm:
                self._rows = [("admin",)]
            elif norm.startswith("INSERT INTO HXQ_API_TOKENS"):
                assert isinstance(params, tuple)
                tokens.append(params)
                self.rowcount = 1
            elif "FROM HXQ_API_TOKENS" in norm:
                self._rows = [
                    (
                        t[0],
                        "u1",
                        t[2],
                        t[3],
                        t[4],
                        t[5],
                        t[6],
                        t[7],
                        t[8],
                        t[9],
                        t[10],
                        t[11],
                        t[12],
                    )
                    for t in tokens
                ]
            elif norm.startswith("UPDATE HXQ_API_TOKENS"):
                assert isinstance(params, tuple)
                self.rowcount = 1 if any(t[0] == params[1] for t in tokens) else 0
            elif norm.startswith("INSERT INTO HXQ_AUDIT_LOG"):
                assert isinstance(params, tuple)
                audits.append(params)
                self.rowcount = 1
            elif "FROM HXQ_AUDIT_LOG" in norm:
                self._rows = list(audits)
            elif norm.startswith("INSERT INTO HXQ_CLI_SESSIONS"):
                assert isinstance(params, tuple)
                sessions.append(params)
                self.rowcount = 1
            elif "SELECT IS_ACTIVE FROM HXQ_CLI_SESSIONS" in norm:
                self._rows = [(0,)]
            elif "FROM HXQ_CLI_SESSIONS" in norm:
                self._rows = [
                    (
                        s[0],
                        "u1",
                        s[2],
                        s[3],
                        s[4],
                        s[5],
                        s[6],
                        s[7],
                        s[8],
                        s[9],
                        s[10],
                        s[11],
                    )
                    for s in sessions
                ]
            elif norm.startswith("UPDATE HXQ_CLI_SESSIONS"):
                self.rowcount = 1 if sessions else 0

        def fetchone(self) -> Any:
            return self._rows[0] if self._rows else None

        def fetchall(self) -> list[Any]:
            return list(self._rows)

        def close(self) -> None:
            return None

    class _FakeConn:
        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

        def commit(self) -> None:
            return None

        def close(self) -> None:
            return None

    return _FakeConn
