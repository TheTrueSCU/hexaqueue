"""Explicit operator job priority-bump and force-requeue controls with audit logging (#234).

Notes/Architectural Intent:
    Exposes privileged ``POST /v1/jobs/{job_id}/priority`` and
    ``POST /v1/jobs/{job_id}/force-requeue`` endpoints gated by
    ``Permission.JOBS_MANAGE_ANY``. Every intervention records an immutable
    ``BoundaryAuditRecord`` when ``app.state.audit_logger`` is configured.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from hexaqueue_core.domain.rbac import AuthzContext, Permission
from hexaqueue_core.domain.security import BoundaryAuditRecord
from hexaqueue_server.adapters.api.auth import require_permission

__all__ = [
    "create_job_controls_router",
    "JobInterventionResponse",
    "PriorityBumpRequest",
]


class PriorityBumpRequest(BaseModel):
    """Payload requesting a scheduling priority override for a job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    priority: int = Field(..., ge=-100, le=100, description="New integer priority")
    reason: str = Field(default="", max_length=512, description="Optional audit reason")


class JobInterventionResponse(BaseModel):
    """Response returned after a priority-bump or force-requeue intervention."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    action: str
    priority: int | None = None
    requeued: bool = False


async def _emit_job_audit(
    request: Request,
    *,
    action: str,
    job_id: str,
    authz: AuthzContext,
    boundary_suffix: str,
) -> None:
    """Record a durable mutation audit event when ``app.state.audit_logger`` is present."""
    logger = getattr(request.app.state, "audit_logger", None)
    if logger is None:
        return
    record = BoundaryAuditRecord(
        action=action,
        authorization_verdict="ALLOWED",
        caller_spiffe_id=authz.principal_id,
        target_boundary=f"rest:post:/v1/jobs/{job_id}/{boundary_suffix}",
        target_resource_id=job_id,
        status_code=200,
    )
    await logger.log_access(record)


def create_job_controls_router() -> APIRouter:
    """Create the sub-router for operator job priority-bump and force-requeue controls.

    Returns:
        Configured ``APIRouter`` for job intervention routes.
    """
    router = APIRouter(tags=["jobs"])

    @router.post(
        "/jobs/{job_id}/priority",
        response_model=JobInterventionResponse,
        summary="Bump scheduling priority for a pending or stalled job",
    )
    async def bump_job_priority(
        job_id: str,
        payload: PriorityBumpRequest,
        request: Request,
        authz: Annotated[
            AuthzContext,
            Depends(
                require_permission(Permission.JOBS_MANAGE_ANY, resource_type="job")
            ),
        ],
    ) -> JobInterventionResponse:
        """Record an operator priority override and emit a durable audit event."""
        overrides: dict[str, int] | None = getattr(
            request.app.state, "job_priority_overrides", None
        )
        if overrides is None:
            overrides = {}
            request.app.state.job_priority_overrides = overrides
        overrides[job_id] = payload.priority
        await _emit_job_audit(
            request,
            action="job_priority_bumped",
            job_id=job_id,
            authz=authz,
            boundary_suffix="priority",
        )
        return JobInterventionResponse(
            job_id=job_id,
            action="job_priority_bumped",
            priority=payload.priority,
        )

    @router.post(
        "/jobs/{job_id}/force-requeue",
        response_model=JobInterventionResponse,
        summary="Force-requeue a stalled or preempted job",
    )
    async def force_requeue_job(
        job_id: str,
        request: Request,
        authz: Annotated[
            AuthzContext,
            Depends(
                require_permission(Permission.JOBS_MANAGE_ANY, resource_type="job")
            ),
        ],
    ) -> JobInterventionResponse:
        """Queue a job for immediate re-dispatch and emit a durable audit event."""
        requeued: list[str] | None = getattr(
            request.app.state, "force_requeued_jobs", None
        )
        if requeued is None:
            requeued = []
            request.app.state.force_requeued_jobs = requeued
        if job_id not in requeued:
            requeued.append(job_id)
        await _emit_job_audit(
            request,
            action="job_force_requeued",
            job_id=job_id,
            authz=authz,
            boundary_suffix="force-requeue",
        )
        return JobInterventionResponse(
            job_id=job_id,
            action="job_force_requeued",
            requeued=True,
        )

    return router
