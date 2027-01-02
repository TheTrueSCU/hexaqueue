"""Unit tests for dashboard auth audit helper."""

from __future__ import annotations

from unittest.mock import MagicMock

from hexaqueue_dashboard.adapters.auth.audit import record_rbac_audit


def test_record_rbac_audit_emits_structured_entry() -> None:
    """Verify record_rbac_audit writes a well-formed allow AuditLogEntry."""
    manager = MagicMock()
    record_rbac_audit(
        manager,
        actor_id="alice",
        action="external_identity.link",
        resource_type="external_identity",
        resource_id="github:42",
        reason="Linked GitHub @alice",
        metadata={"provider": "github", "external_login": "alice"},
    )
    manager.rbac_store.record_audit_event.assert_called_once()
    entry = manager.rbac_store.record_audit_event.call_args.args[0]
    assert entry.actor_id == "alice"
    assert entry.action == "external_identity.link"
    assert entry.resource_type == "external_identity"
    assert entry.resource_id == "github:42"
    assert entry.outcome == "allow"
    assert entry.metadata == {"provider": "github", "external_login": "alice"}
