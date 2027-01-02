"""Audit ledger helper for dashboard RBAC and authentication mutations.

Notes/Architectural Intent:
    Centralizes ``AuditLogEntry`` emission so both FastAPI auth routes and
    NiceGUI dialogs record uniform, structured audit entries into
    ``DashboardAuthManager.rbac_store``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from hexaqueue_core.domain.rbac import AuditLogEntry
from hexaqueue_dashboard.adapters.auth.manager import DashboardAuthManager

__all__ = [
    "record_rbac_audit",
]


def record_rbac_audit(
    manager: DashboardAuthManager,
    *,
    actor_id: str,
    action: str,
    resource_type: str,
    resource_id: str,
    reason: str,
    metadata: dict[str, object] | None = None,
) -> None:
    """Append an allow audit event to ``manager.rbac_store``.

    Args:
        manager: Active ``DashboardAuthManager`` exposing ``rbac_store``.
        actor_id: Acting principal identifier.
        action: Canonical action name (e.g. ``external_identity.link``).
        resource_type: Target resource category (e.g. ``external_identity``).
        resource_id: Target resource identifier.
        reason: Human-readable decision rationale.
        metadata: Optional non-secret contextual metadata mapping.
    """
    manager.rbac_store.record_audit_event(
        AuditLogEntry(
            event_id=f"aud-{uuid4().hex[:12]}",
            timestamp=datetime.now(UTC).isoformat(),
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome="allow",
            reason=reason,
            metadata=metadata or {},
        )
    )
