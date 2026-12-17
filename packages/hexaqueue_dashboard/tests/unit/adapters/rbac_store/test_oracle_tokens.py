"""Unit tests for _OracleTokensSessionsMixin and Oracle external identity methods."""

from __future__ import annotations

from typing import Any

import pytest

from hexaqueue_core.domain.rbac import ApiTokenSpec, AuditLogEntry, CliSessionRecord
from hexaqueue_dashboard.adapters.rbac_store.oracle import OracleAdbRbacPolicyAdapter
from hexaqueue_dashboard.adapters.rbac_store.oracle_tokens import (
    _OracleTokensSessionsMixin,
)
from hexaqueue_dashboard.domain.rbac import ExternalIdentityLink


def test_oracle_tokens_mixin_abstract_hooks() -> None:
    """Verify _OracleTokensSessionsMixin requires _connect and _ensure_schema."""
    mixin = _OracleTokensSessionsMixin()
    with pytest.raises(NotImplementedError):
        mixin._connect()
    with pytest.raises(NotImplementedError):
        mixin._ensure_schema(None)


def test_oracle_tokens_audit_and_sessions_hermetic() -> None:
    """Verify Oracle token, audit, CLI session, and external identity operations."""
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
                matches = [
                    ("u1",)
                    for e in ext_links
                    if e["provider"] == params[0] and e["external_id"] == params[1]
                ]
                self._rows = matches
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

    store = OracleAdbRbacPolicyAdapter(connection_factory=_FakeConn)
    tok = ApiTokenSpec(
        token_id="t1",
        principal_id="u1",
        name="ci",
        token_prefix="hxq_1",
        hashed_secret="sec",
        created_at="2026-01-01T00:00:00Z",
    )
    store.create_api_token(tok)
    assert store.get_api_token_by_prefix("hxq_1") is not None
    assert len(store.list_api_tokens("u1")) == 1
    assert len(store.list_api_tokens()) == 1
    assert store.revoke_api_token("t1", "2026-01-02T00:00:00Z") is True

    store.record_audit_event(
        AuditLogEntry(
            event_id="e1",
            timestamp="2026-01-01T00:00:00Z",
            actor_id="u1",
            action="create",
            resource_type="token",
            resource_id="t1",
            outcome="allow",
        )
    )
    assert len(store.list_audit_events(actor_id="u1")) == 1
    assert len(store.list_audit_events()) == 1

    sess = CliSessionRecord(
        session_id="s1",
        principal_id="u1",
        device_label="dev",
        jti="j1",
        issued_at="2026-01-01T00:00:00Z",
        expires_at="2026-02-01T00:00:00Z",
        last_seen_at="2026-01-01T00:00:00Z",
    )
    store.create_cli_session(sess)
    assert len(store.list_cli_sessions("u1")) == 1
    assert len(store.list_cli_sessions()) == 1
    assert store.suspend_cli_session("s1") is True
    assert store.resume_cli_session("s1") is True
    assert store.revoke_cli_session("s1", "u1", "2026-01-02T00:00:00Z") is True
    assert store.revoke_all_cli_sessions("u1", "2026-01-03T00:00:00Z") == 1
    assert store.is_jti_revoked("j1") is True

    store.link_external_identity(
        ExternalIdentityLink(
            principal_id="u1",
            provider="github",
            external_id="gh-1",
            external_login="octocat",
            linked_at="2026-01-01T00:00:00Z",
        )
    )
    assert len(store.get_external_identities("u1")) == 1
    assert store.find_principal_by_external_identity("github", "gh-1") is not None
    assert store.unlink_external_identity("u1", "github") is True
