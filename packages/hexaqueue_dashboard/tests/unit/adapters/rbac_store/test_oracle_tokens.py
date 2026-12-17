"""Unit tests for _OracleTokensSessionsMixin and Oracle external identity methods."""

from __future__ import annotations

import pytest

from hexaqueue_core.domain.rbac import ApiTokenSpec, AuditLogEntry, CliSessionRecord
from hexaqueue_dashboard.adapters.rbac_store.oracle import OracleAdbRbacPolicyAdapter
from hexaqueue_dashboard.adapters.rbac_store.oracle_tokens import (
    _OracleTokensSessionsMixin,
)
from hexaqueue_dashboard.domain.rbac import ExternalIdentityLink

from .conftest import make_oracle_tokens_conn_factory


def test_oracle_tokens_mixin_abstract_hooks() -> None:
    """Verify _OracleTokensSessionsMixin requires _connect and _ensure_schema."""
    mixin = _OracleTokensSessionsMixin()
    with pytest.raises(NotImplementedError):
        mixin._connect()
    with pytest.raises(NotImplementedError):
        mixin._ensure_schema(None)


def test_oracle_tokens_audit_and_sessions_hermetic() -> None:
    """Verify Oracle token, audit, CLI session, and external identity operations."""
    store = OracleAdbRbacPolicyAdapter(
        connection_factory=make_oracle_tokens_conn_factory()
    )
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
