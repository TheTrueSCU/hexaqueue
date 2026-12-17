"""Unit tests for InMemoryRbacPolicyAdapter."""

from hexaqueue_core.domain.rbac import ApiTokenSpec, AuditLogEntry, CliSessionRecord
from hexaqueue_dashboard.adapters.rbac_store.memory import InMemoryRbacPolicyAdapter
from hexaqueue_dashboard.domain.rbac import ExternalIdentityLink, RbacPrincipal


def test_in_memory_rbac_adapter_full_contract() -> None:
    """Verify InMemoryRbacPolicyAdapter principals, external links, tokens, audit, and sessions."""
    adapter = InMemoryRbacPolicyAdapter(
        initial=[
            RbacPrincipal(
                principal_id="u1", hashed_secret="h1", roles=frozenset({"admin"})
            )
        ]
    )
    fetched = adapter.get_principal("u1")
    assert fetched is not None
    assert fetched.principal_id == "u1"

    link = ExternalIdentityLink(
        principal_id="u1",
        provider="github",
        external_id="gh-1",
        external_login="octocat",
        linked_at="2026-01-01T00:00:00Z",
    )
    adapter.link_external_identity(link)
    assert len(adapter.get_external_identities("u1")) == 1
    assert adapter.find_principal_by_external_identity("github", "gh-1") is not None
    assert adapter.unlink_external_identity("u1", "github") is True
    assert adapter.unlink_external_identity("u1", "github") is False

    token = ApiTokenSpec(
        token_id="tok-1",
        principal_id="u1",
        name="ci-token",
        token_prefix="hxq_abc",
        hashed_secret="secret",
        created_at="2026-01-01T00:00:00Z",
    )
    adapter.create_api_token(token)
    assert adapter.get_api_token_by_prefix("hxq_abc") is not None
    assert len(adapter.list_api_tokens("u1")) == 1
    assert adapter.revoke_api_token("tok-1", "2026-01-02T00:00:00Z") is True
    assert adapter.revoke_api_token("missing", "2026-01-02T00:00:00Z") is False

    adapter.record_audit_event(
        AuditLogEntry(
            event_id="ev-1",
            timestamp="2026-01-01T00:00:00Z",
            actor_id="u1",
            action="login",
            resource_type="session",
            resource_id="s-1",
            outcome="allow",
        )
    )
    assert len(adapter.list_audit_events(actor_id="u1")) == 1
    assert len(adapter.list_audit_events()) == 1

    sess = CliSessionRecord(
        session_id="s-1",
        principal_id="u1",
        device_label="laptop",
        jti="jti-1",
        issued_at="2026-01-01T00:00:00Z",
        expires_at="2026-02-01T00:00:00Z",
        last_seen_at="2026-01-01T00:00:00Z",
    )
    adapter.create_cli_session(sess)
    assert len(adapter.list_cli_sessions("u1")) == 1
    assert adapter.suspend_cli_session("s-1") is True
    assert adapter.resume_cli_session("s-1") is True
    assert adapter.is_jti_revoked("jti-1") is False
    assert adapter.revoke_cli_session("s-1", "u1", "2026-01-02T00:00:00Z") is True
    assert adapter.is_jti_revoked("jti-1") is True
    assert adapter.revoke_all_cli_sessions("u1", "2026-01-03T00:00:00Z") == 0

    assert adapter.delete_principal("u1") is True
    assert adapter.delete_principal("u1") is False
