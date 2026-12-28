"""REST API router for querying the durable boundary audit trail (#234).

Notes/Architectural Intent:
    Exposes read-only ``GET /v1/audit`` restricted to elevated ``admin`` and
    read-only ``auditor`` roles so compliance and governance dashboards can
    inspect historical mutations and boundary traversals without granting
    write permissions.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from hexaqueue_core.domain.rbac import AuthzContext
from hexaqueue_core.domain.security import BoundaryAuditRecord
from hexaqueue_server.adapters.api.auth import get_authz_context
from hexaqueue_server.adapters.storage.audit import DatabaseBoundaryAuditLoggerAdapter

__all__ = [
    "create_server_audit_router",
]


def _require_audit_reader(ctx: AuthzContext) -> None:
    """Allow only elevated admins or read-only auditors to query audit trails."""
    if ctx.is_elevated or "auditor" in ctx.roles:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Audit trail access requires admin or auditor role.",
    )


def create_server_audit_router() -> APIRouter:
    """Create the FastAPI router exposing ``GET /v1/audit``.

    Returns:
        Configured ``APIRouter`` for audit trail queries.
    """
    router = APIRouter(prefix="/v1/audit", tags=["audit"])

    @router.get(
        "",
        response_model=list[BoundaryAuditRecord],
        summary="List recent durable boundary audit records",
    )
    async def list_audit_records(
        request: Request,
        ctx: Annotated[AuthzContext, Depends(get_authz_context)],
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        action: Annotated[str | None, Query(max_length=128)] = None,
        verdict: Annotated[str | None, Query(max_length=32)] = None,
        target_boundary: Annotated[str | None, Query(max_length=256)] = None,
        actor: Annotated[str | None, Query(max_length=256)] = None,
    ) -> list[BoundaryAuditRecord]:
        """Return filtered boundary audit records ordered chronologically.

        Args:
            request: Inbound FastAPI request.
            ctx: Resolved caller authorization context.
            limit: Maximum number of records to return.
            action: Optional exact action filter.
            verdict: Optional exact authorization verdict filter.
            target_boundary: Optional substring filter on target boundary path.
            actor: Optional substring filter on caller SPIFFE ID.

        Returns:
            List of matching ``BoundaryAuditRecord`` entries.

        Raises:
            HTTPException: 403 if caller lacks ``admin`` or ``auditor`` role.
        """
        _require_audit_reader(ctx)
        logger = getattr(request.app.state, "audit_logger", None)
        if logger is None:
            return []
        if isinstance(logger, DatabaseBoundaryAuditLoggerAdapter):
            return await logger.query_records(
                limit=limit,
                action=action,
                verdict=verdict,
                target_boundary=target_boundary,
                actor=actor,
            )
        records: list[BoundaryAuditRecord] = await logger.get_recent_records(
            limit=limit
        )
        if action:
            records = [r for r in records if r.action == action]
        if verdict:
            records = [r for r in records if r.authorization_verdict == verdict]
        if target_boundary:
            records = [r for r in records if target_boundary in r.target_boundary]
        if actor:
            records = [
                r for r in records if r.caller_spiffe_id and actor in r.caller_spiffe_id
            ]
        return records

    return router
