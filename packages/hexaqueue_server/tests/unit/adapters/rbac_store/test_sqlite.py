"""Unit tests for SqliteRbacPolicyAdapter."""

from pathlib import Path

import pytest

from hexaqueue_core.domain.rbac import ApiTokenSpec, AuditLogEntry, CliSessionRecord
from hexaqueue_server.adapters.rbac_store.sqlite import SqliteRbacPolicyAdapter
from hexaqueue_server.domain.rbac import RbacPrincipal


def test_sqlite_rbac_adapter_roundtrip(tmp_path: Path) -> None:
    """Verify SqliteRbacPolicyAdapter persists principals."""
    adapter = SqliteRbacPolicyAdapter(db_path=tmp_path / "rbac.db")
    adapter.upsert_principal(
        RbacPrincipal(
            principal_id="u1", hashed_secret="h1", roles=frozenset({"viewer"})
        )
    )
    fetched = adapter.get_principal("u1")
    assert fetched is not None
    assert "viewer" in fetched.roles


def test_sqlite_api_tokens_audit_and_cli_sessions(tmp_path: Path) -> None:
    """Exercise API tokens, audit log queries, and CLI session lifecycle in SQLite."""
    adapter = SqliteRbacPolicyAdapter(db_path=tmp_path / "rbac_full.db")
    adapter.upsert_principal(
        RbacPrincipal(
            principal_id="alice", hashed_secret="h1", roles=frozenset({"admin"})
        )
    )

    with pytest.raises(KeyError, match="Unknown principal_id"):
        adapter.create_api_token(
            ApiTokenSpec(
                token_id="tok_bad",
                principal_id="ghost",
                name="bad",
                token_prefix="hxq_bad",
                hashed_secret="h",
                created_at="2026-12-01T00:00:00Z",
            )
        )

    tok = ApiTokenSpec(
        token_id="tok_1",
        principal_id="alice",
        name="ci-token",
        token_prefix="hxq_abc",
        hashed_secret="h_tok",
        permissions=frozenset({"jobs:read"}),
        allowed_queues=frozenset({"default"}),
        allowed_templates=frozenset({"base"}),
        max_concurrency=4,
        created_at="2026-12-01T00:00:00Z",
    )
    adapter.create_api_token(tok)
    fetched_tok = adapter.get_api_token_by_prefix("hxq_abc")
    assert fetched_tok is not None
    assert fetched_tok.token_id == "tok_1"
    assert len(adapter.list_api_tokens("alice")) == 1
    assert len(adapter.list_api_tokens()) == 1
    assert adapter.revoke_api_token("tok_1", "2026-12-02T00:00:00Z") is True
    assert adapter.revoke_api_token("tok_1", "2026-12-02T00:00:00Z") is False

    adapter.record_audit_event(
        AuditLogEntry(
            event_id="evt_1",
            timestamp="2026-12-01T00:00:00Z",
            actor_id="alice",
            action="team.create",
            resource_type="team",
            resource_id="ml",
            outcome="allow",
            reason="admin",
            metadata={"env": "test"},
        )
    )
    assert len(adapter.list_audit_events("alice")) == 1
    assert len(adapter.list_audit_events()) == 1

    with pytest.raises(KeyError, match="Unknown principal_id"):
        adapter.create_cli_session(
            CliSessionRecord(
                session_id="s_bad",
                principal_id="ghost",
                device_label="dev",
                os_name="linux",
                client_ip="127.0.0.1",
                jti="jti_bad",
                status="active",
                issued_at="2026-12-01T00:00:00Z",
                expires_at="2026-12-08T00:00:00Z",
                last_seen_at="2026-12-01T00:00:00Z",
            )
        )

    session = CliSessionRecord(
        session_id="s_1",
        principal_id="alice",
        device_label="laptop",
        os_name="linux",
        client_ip="127.0.0.1",
        jti="jti_1",
        status="active",
        issued_at="2026-12-01T00:00:00Z",
        expires_at="2026-12-08T00:00:00Z",
        last_seen_at="2026-12-01T00:00:00Z",
    )
    adapter.create_cli_session(session)
    assert len(adapter.list_cli_sessions("alice")) == 1
    assert adapter.is_jti_revoked("jti_1") is False

    assert adapter.suspend_cli_session("s_1", "alice") is True
    assert adapter.is_jti_revoked("jti_1") is True
    assert adapter.resume_cli_session("s_1", "alice") is True
    assert adapter.suspend_cli_session("s_1") is True
    assert adapter.resume_cli_session("s_1") is True

    assert adapter.revoke_cli_session("s_1", "alice", "2026-12-02T00:00:00Z") is True
    assert adapter.list_cli_sessions("alice", include_revoked=False) == []
    assert len(adapter.list_cli_sessions("alice", include_revoked=True)) == 1

    s2 = session.model_copy(update={"session_id": "s_2", "jti": "jti_2"})
    adapter.create_cli_session(s2)
    assert adapter.revoke_cli_session("s_2", None, "2026-12-02T00:00:00Z") is True

    s3 = session.model_copy(update={"session_id": "s_3", "jti": "jti_3"})
    adapter.create_cli_session(s3)
    assert adapter.revoke_all_cli_sessions("alice", "2026-12-02T00:00:00Z") == 1
