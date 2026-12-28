"""Explicit operator node-intervention REST routes with durable audit logging (#234).

Notes/Architectural Intent:
    Separates non-destructive ``cordon`` (stop new leases) and ``drain`` (allow
    in-flight jobs to complete before scale-down) from hard ``quarantine``
    actions, recording an immutable ``BoundaryAuditRecord`` for every mutation.
    All mutating routes require ``Permission.NODES_DRAIN``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from hexaqueue_core.domain.rbac import AuthzContext, Permission
from hexaqueue_core.domain.security import BoundaryAuditRecord
from hexaqueue_server.adapters.api.auth import require_permission

__all__ = [
    "create_node_controls_router",
    "NodeControlStateResponse",
]


class NodeControlStateResponse(BaseModel):
    """Current operator control flags for a compute worker node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: str
    cordoned: bool = False
    draining: bool = False
    quarantined: bool = False


def _ensure_state_set(request: Request, attr: str) -> set[str]:
    """Retrieve or lazily initialize a node-ID tracking set on ``app.state``."""
    state = request.app.state
    existing = getattr(state, attr, None)
    if existing is None:
        existing = set()
        setattr(state, attr, existing)
    return existing


def _build_control_response(request: Request, node_id: str) -> NodeControlStateResponse:
    """Snapshot the current control flags for ``node_id``."""
    return NodeControlStateResponse(
        node_id=node_id,
        cordoned=node_id in _ensure_state_set(request, "cordoned_nodes"),
        draining=node_id in _ensure_state_set(request, "draining_nodes"),
        quarantined=node_id in _ensure_state_set(request, "quarantined_nodes"),
    )


async def _emit_control_audit(
    request: Request,
    *,
    action: str,
    node_id: str,
    authz: AuthzContext,
) -> None:
    """Record a durable mutation audit event when ``app.state.audit_logger`` is present."""
    logger = getattr(request.app.state, "audit_logger", None)
    if logger is None:
        return
    record = BoundaryAuditRecord(
        action=action,
        authorization_verdict="ALLOWED",
        caller_spiffe_id=authz.principal_id,
        target_boundary=f"rest:post:/v1/nodes/{node_id}/{action.removeprefix('node_')}",
        target_resource_id=node_id,
        status_code=200,
    )
    await logger.log_access(record)


def create_node_controls_router() -> APIRouter:
    """Create the sub-router for explicit cordon, uncordon, drain, and quarantine controls.

    Returns:
        Configured ``APIRouter`` with node control routes.
    """
    router = APIRouter(tags=["nodes"])

    @router.get(
        "/nodes/{node_id}/control-state",
        response_model=NodeControlStateResponse,
        summary="Inspect operator cordon/drain/quarantine state for a node",
    )
    def get_node_control_state(
        node_id: str,
        request: Request,
        _authz: Annotated[
            AuthzContext,
            Depends(require_permission(Permission.NODES_READ, resource_type="node")),
        ],
    ) -> NodeControlStateResponse:
        """Return the current operator control flags for a node."""
        return _build_control_response(request, node_id)

    @router.post(
        "/nodes/{node_id}/cordon",
        response_model=NodeControlStateResponse,
        summary="Cordon node to prevent scheduling new job leases",
    )
    async def cordon_node(
        node_id: str,
        request: Request,
        authz: Annotated[
            AuthzContext,
            Depends(require_permission(Permission.NODES_DRAIN, resource_type="node")),
        ],
    ) -> NodeControlStateResponse:
        """Mark a node as cordoned without interrupting in-flight jobs."""
        _ensure_state_set(request, "cordoned_nodes").add(node_id)
        await _emit_control_audit(
            request, action="node_cordoned", node_id=node_id, authz=authz
        )
        return _build_control_response(request, node_id)

    @router.post(
        "/nodes/{node_id}/uncordon",
        response_model=NodeControlStateResponse,
        summary="Remove cordon from node so scheduling resumes",
    )
    async def uncordon_node(
        node_id: str,
        request: Request,
        authz: Annotated[
            AuthzContext,
            Depends(require_permission(Permission.NODES_DRAIN, resource_type="node")),
        ],
    ) -> NodeControlStateResponse:
        """Clear cordon/drain flags for a node so it accepts new leases."""
        _ensure_state_set(request, "cordoned_nodes").discard(node_id)
        _ensure_state_set(request, "draining_nodes").discard(node_id)
        await _emit_control_audit(
            request, action="node_uncordoned", node_id=node_id, authz=authz
        )
        return _build_control_response(request, node_id)

    @router.post(
        "/nodes/{node_id}/drain",
        response_model=NodeControlStateResponse,
        summary="Drain node: stop new leases while allowing in-flight jobs to finish",
    )
    async def drain_node(
        node_id: str,
        request: Request,
        authz: Annotated[
            AuthzContext,
            Depends(require_permission(Permission.NODES_DRAIN, resource_type="node")),
        ],
    ) -> NodeControlStateResponse:
        """Mark a node as cordoned and draining."""
        _ensure_state_set(request, "cordoned_nodes").add(node_id)
        _ensure_state_set(request, "draining_nodes").add(node_id)
        await _emit_control_audit(
            request, action="node_drained", node_id=node_id, authz=authz
        )
        return _build_control_response(request, node_id)

    @router.post(
        "/nodes/{node_id}/quarantine",
        response_model=NodeControlStateResponse,
        summary="Quarantine node and block all scheduling",
    )
    async def quarantine_node(
        node_id: str,
        request: Request,
        authz: Annotated[
            AuthzContext,
            Depends(require_permission(Permission.NODES_DRAIN, resource_type="node")),
        ],
    ) -> NodeControlStateResponse:
        """Mark a node as quarantined and cordoned pending operator remediation."""
        _ensure_state_set(request, "cordoned_nodes").add(node_id)
        _ensure_state_set(request, "quarantined_nodes").add(node_id)
        await _emit_control_audit(
            request, action="node_quarantined", node_id=node_id, authz=authz
        )
        return _build_control_response(request, node_id)

    return router
