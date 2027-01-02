"""Internal worker pool registration, pull leasing, and slice reporting REST endpoints.

Notes/Architectural Intent:
    Serves the worker-only interface listening on internal cluster ports (e.g. 8001
    over private VNIC) per the ADR-007 amendment. Validates incoming requests via the
    shared cluster join token (X-Hexaqueue-Join-Token) and orchestrates pull-based
    test slice execution through the SliceLeaseCoordinator.
"""

import os
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Request,
    Response,
    status,
)
from hexastack_core.adapters.logging import get_logger
from hexastack_core.domain.exceptions import DependencyResolutionError
from hexastack_core.ports.container import ContainerPort
from pydantic import BaseModel, Field

from hexaqueue_core.domain.lease import (
    SliceLease,
    SliceReportPayload,
    TrustTier,
    WorkerRegistration,
)
from hexaqueue_core.domain.rbac import AuditLogEntry
from hexaqueue_core.domain.security import BoundaryAuditRecord
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_server.domain.lease_coordinator import SliceLeaseCoordinator


async def _record_worker_lifecycle_audit(
    request: Request,
    *,
    action: str,
    worker_id: str,
    actor_id: str,
    reason: str,
    boundary_suffix: str,
    metadata: dict[str, object] | None = None,
) -> None:
    """Persist worker join/leave events to ``audit_logger`` and ``rbac_store``."""
    audit_logger = getattr(request.app.state, "audit_logger", None)
    if audit_logger is not None:
        await audit_logger.log_access(
            BoundaryAuditRecord(
                action=action,
                authorization_verdict="ALLOWED",
                caller_spiffe_id=actor_id,
                target_boundary=f"rest:post:/v1/worker/{boundary_suffix}",
                target_resource_id=worker_id,
                status_code=200,
            )
        )
    rbac_store = getattr(request.app.state, "rbac_store", None)
    record_fn = getattr(rbac_store, "record_audit_event", None)
    if callable(record_fn):
        record_fn(
            AuditLogEntry(
                event_id=f"aud-{uuid4().hex[:12]}",
                timestamp=datetime.now(UTC).isoformat(),
                actor_id=actor_id,
                action=action,
                resource_type="worker",
                resource_id=worker_id,
                outcome="allow",
                reason=reason,
                metadata=metadata or {},
            )
        )


def get_lease_coordinator(request: Request) -> SliceLeaseCoordinator:
    """Dependency provider resolving the active SliceLeaseCoordinator from DI container.

    Args:
        request: Incoming FastAPI Request providing application container.

    Returns:
        The SliceLeaseCoordinator instance registered in the application container.

    Raises:
        DependencyResolutionError: If SliceLeaseCoordinator is not registered in container.
    """
    container = getattr(request.app.state, "container", None)
    if isinstance(container, ContainerPort) and SliceLeaseCoordinator in container:
        return container.resolve(SliceLeaseCoordinator)
    msg = "SliceLeaseCoordinator is not registered in request.app.state.container"
    raise DependencyResolutionError(msg)


class WorkerHeartbeatRequest(BaseModel):
    """Worker pulse payload including currently leased task identifiers and telemetry."""

    active_lease_ids: list[str] = Field(
        default_factory=list, description="Lease IDs actively executing on this worker"
    )
    cpu_utilization_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=100.0,
        description="Observed worker CPU utilization (%)",
    )
    load_average: tuple[float, float, float] | None = Field(
        default=None,
        description="Observed system load averages (1m, 5m, 15m)",
    )
    memory_used_mb: int | None = Field(
        default=None, ge=0, description="Observed worker RAM used in MB"
    )
    memory_total_mb: int | None = Field(
        default=None, ge=0, description="Observed worker total RAM in MB"
    )
    scratch_used_mb: int | None = Field(
        default=None, ge=0, description="Observed worker scratch disk used in MB"
    )
    scratch_total_mb: int | None = Field(
        default=None, ge=0, description="Observed worker total scratch disk in MB"
    )


class LeaseQueryRequest(BaseModel):
    """Parameters for long-polling slice leases."""

    available_ocpus: int = Field(default=1, ge=1, description="Available worker OCPUs")
    timeout_seconds: float = Field(
        default=5.0, ge=0.0, le=60.0, description="Long-poll timeout in seconds"
    )


def verify_join_token(
    x_hexaqueue_join_token: Annotated[str | None, Header()] = None,
) -> None:
    """Verify cluster join token from request header against environment secret.

    Raises:
        HTTPException: 403 Forbidden if join token does not match configured secret.
    """
    expected_token = os.environ.get("HEXAQUEUE_JOIN_TOKEN")
    if expected_token and x_hexaqueue_join_token != expected_token:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing X-Hexaqueue-Join-Token header",
        )


def _assign_personal_worker_id(
    owner: str, requested_id: str, coord: SliceLeaseCoordinator
) -> str:
    """Return ``requested_id`` if it already matches ``<owner>-##``, else next slot."""
    import re

    owner_slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", owner).strip("-") or "user"
    pattern = re.compile(rf"^{re.escape(owner_slug)}-(\d+)$")
    if pattern.match(requested_id):
        return requested_id
    existing_workers = getattr(coord, "_registered_workers", {})
    used_nums = {
        int(m.group(1))
        for wid in existing_workers
        if (m := pattern.match(wid)) is not None
    }
    next_num = 1
    while next_num in used_nums:
        next_num += 1
    return f"{owner_slug}-{next_num:02d}"


def _verify_worker_admin(
    request: Request,
    *,
    requested_admin: bool,
    x_hexaqueue_elevate: bool,
    x_hexaqueue_admin_token: str | None,
    bearer: str | None,
) -> bool:
    """Return True when the caller holds verified admin credentials."""
    configured_admin = os.environ.get("HEXAQUEUE_ADMIN_TOKEN")
    provided_token = x_hexaqueue_admin_token or bearer
    if configured_admin and provided_token == configured_admin:
        return True
    if (
        not configured_admin
        and os.environ.get("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "0") == "1"
        and (requested_admin or x_hexaqueue_elevate)
    ):
        return True
    if bearer:
        from hexaqueue_server.adapters.api.auth import (
            _is_jwt_admin,
            _verify_jwt_identity,
        )

        return _is_jwt_admin(_verify_jwt_identity(bearer, request), request)
    return False


def _enforce_worker_registration(
    reg: WorkerRegistration,
    coord: SliceLeaseCoordinator,
    request: Request,
    *,
    x_hexaqueue_user: str | None,
    x_hexaqueue_elevate: bool,
    x_hexaqueue_admin_token: str | None,
    authorization: str | None,
) -> tuple[WorkerRegistration, bool]:
    """Apply backend trust-tier, pool, and ``<owner>-##`` naming rules."""
    bearer = (
        authorization[7:].strip()
        if isinstance(authorization, str) and authorization.startswith("Bearer ")
        else None
    )
    is_verified_admin = _verify_worker_admin(
        request,
        requested_admin=reg.requested_admin,
        x_hexaqueue_elevate=x_hexaqueue_elevate,
        x_hexaqueue_admin_token=x_hexaqueue_admin_token,
        bearer=bearer,
    )
    if (reg.requested_admin or x_hexaqueue_elevate) and not is_verified_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin authorization required to register TEAM or SHARED nodes.",
        )

    effective_labels = dict(reg.labels)
    effective_worker_id = reg.worker_id
    if is_verified_admin:
        effective_tier = reg.trust_tier
        effective_owner = reg.owner_id or x_hexaqueue_user or "admin"
        effective_labels.setdefault("pool", effective_tier.value.lower())
    elif x_hexaqueue_user or bearer:
        effective_tier = TrustTier.PERSONAL
        bearer_owner: str | None = None
        if bearer:
            from hexaqueue_server.adapters.api.auth import _verify_jwt_identity

            jwt_id = _verify_jwt_identity(bearer, request)
            if jwt_id is not None and getattr(jwt_id, "user_id", None):
                bearer_owner = str(jwt_id.user_id).strip()
        effective_owner = (
            bearer_owner or x_hexaqueue_user or reg.owner_id or "default"
        ).strip()
        effective_labels["pool"] = "personal"
        effective_labels["trust_tier"] = TrustTier.PERSONAL.value
        effective_worker_id = _assign_personal_worker_id(
            effective_owner, effective_worker_id, coord
        )
    else:
        effective_tier = reg.trust_tier
        effective_owner = reg.owner_id

    effective_reg = reg.model_copy(
        update={
            "worker_id": effective_worker_id,
            "labels": effective_labels,
            "trust_tier": effective_tier,
            "owner_id": effective_owner,
            "requested_admin": False,
        }
    )
    return effective_reg, is_verified_admin


def create_worker_pool_router(
    coordinator: SliceLeaseCoordinator | None = None,
) -> APIRouter:
    """Construct APIRouter for internal worker node registration, pull leasing, and reporting.

    Args:
        coordinator: Optional SliceLeaseCoordinator override.

    Returns:
        APIRouter bound to worker pull operations.
    """
    router = APIRouter(dependencies=[Depends(verify_join_token)])

    def _get_coord(request: Request) -> SliceLeaseCoordinator:
        if coordinator is not None:
            return coordinator
        return get_lease_coordinator(request)

    # 1. Worker Registration
    @router.post(
        "/worker/register",
        status_code=status.HTTP_201_CREATED,
        summary="Register a compute worker node with the cluster coordinator",
    )
    async def register_worker(
        reg: WorkerRegistration,
        coord: Annotated[SliceLeaseCoordinator, Depends(_get_coord)],
        request: Request,
        x_hexaqueue_user: Annotated[str | None, Header()] = None,
        x_hexaqueue_elevate: Annotated[bool, Header()] = False,
        x_hexaqueue_admin_token: Annotated[str | None, Header()] = None,
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict[str, str]:
        effective_reg, is_verified_admin = _enforce_worker_registration(
            reg,
            coord,
            request,
            x_hexaqueue_user=x_hexaqueue_user,
            x_hexaqueue_elevate=x_hexaqueue_elevate,
            x_hexaqueue_admin_token=x_hexaqueue_admin_token,
            authorization=authorization,
        )
        await coord.register_worker(effective_reg)
        await _record_worker_lifecycle_audit(
            request,
            action="worker.join",
            worker_id=effective_reg.worker_id,
            actor_id=effective_reg.owner_id or effective_reg.worker_id,
            reason=f"Worker '{effective_reg.worker_id}' joined ({effective_reg.trust_tier})",
            boundary_suffix="register",
            metadata={
                "trust_tier": str(effective_reg.trust_tier),
                "owner_id": effective_reg.owner_id or "",
                "pool": effective_reg.labels.get("pool", ""),
                "admin": is_verified_admin,
            },
        )
        if effective_reg.trust_tier in (TrustTier.TEAM, TrustTier.SHARED):
            get_logger(__name__).info(
                f"audit.worker.register worker_id={effective_reg.worker_id} "
                f"trust_tier={effective_reg.trust_tier} "
                f"owner_id={effective_reg.owner_id} admin={is_verified_admin}"
            )
        return {
            "status": "registered",
            "worker_id": effective_reg.worker_id,
            "trust_tier": str(effective_reg.trust_tier),
            "pool": effective_reg.labels.get("pool", ""),
        }

    # 1b. Worker Graceful Deregistration
    @router.post(
        "/worker/{worker_id}/deregister",
        summary="Gracefully deregister a worker node on explicit leave or Ctrl+C",
    )
    async def deregister_worker(
        worker_id: str,
        request: Request,
        coord: Annotated[SliceLeaseCoordinator, Depends(_get_coord)],
    ) -> dict[str, str]:
        removed = await coord.deregister_worker(worker_id)
        if removed:
            await _record_worker_lifecycle_audit(
                request,
                action="worker.leave",
                worker_id=worker_id,
                actor_id=worker_id,
                reason=f"Worker '{worker_id}' gracefully deregistered",
                boundary_suffix=f"{worker_id}/deregister",
            )
        return {
            "status": "deregistered" if removed else "not_found",
            "worker_id": worker_id,
        }

    # 2. Worker Heartbeat
    @router.post(
        "/worker/{worker_id}/heartbeat",
        summary="Record worker heartbeat and renew active leases",
    )
    async def worker_heartbeat(
        worker_id: str,
        coord: Annotated[SliceLeaseCoordinator, Depends(_get_coord)],
        req: WorkerHeartbeatRequest | None = None,
    ) -> dict[str, Any]:
        active_ids = req.active_lease_ids if req else None
        telemetry: dict[str, Any] | None = None
        if req is not None:
            raw_telemetry: dict[str, Any] = {
                "cpu_utilization_pct": req.cpu_utilization_pct,
                "load_average": req.load_average,
                "memory_used_mb": req.memory_used_mb,
                "memory_total_mb": req.memory_total_mb,
                "scratch_used_mb": req.scratch_used_mb,
                "scratch_total_mb": req.scratch_total_mb,
            }
            telemetry = {k: v for k, v in raw_telemetry.items() if v is not None}
        acknowledged = await coord.record_heartbeat(
            worker_id, active_ids, telemetry=telemetry
        )
        if not acknowledged:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Worker '{worker_id}' is not registered",
            )
        cancelled_ids = coord.get_cancelled_lease_ids(active_ids)
        return {
            "status": "ok",
            "worker_id": worker_id,
            "cancelled_lease_ids": cancelled_ids,
        }

    # 3. Pull/Lease Slice
    @router.post(
        "/worker/{worker_id}/lease",
        response_model=SliceLease | None,
        summary="Long-poll for a pending test slice lease",
    )
    async def lease_slice(
        worker_id: str,
        coord: Annotated[SliceLeaseCoordinator, Depends(_get_coord)],
        params: LeaseQueryRequest | None = None,
    ) -> Any:
        ocpus = params.available_ocpus if params else 1
        timeout = params.timeout_seconds if params else 5.0
        lease = await coord.lease_slice(
            worker_id=worker_id,
            available_ocpus=ocpus,
            timeout_seconds=timeout,
        )
        if lease is None:
            return Response(status_code=status.HTTP_204_NO_CONTENT)
        return lease

    # 4. Report Slice Outcome
    @router.post(
        "/worker/{worker_id}/report",
        summary="Report completed slice outcomes and coverage collateral",
    )
    async def report_slice(
        worker_id: str,
        report: SliceReportPayload,
        coord: Annotated[SliceLeaseCoordinator, Depends(_get_coord)],
    ) -> dict[str, str]:
        accepted = await coord.report_slice_outcome(report)
        if not accepted:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Lease '{report.lease_id}' is missing, already completed, or revoked",
            )
        return {"status": "recorded", "slice_id": report.slice_id}

    # 4b. Append Incremental Worker Log Chunks
    @router.post(
        "/worker/{worker_id}/logs/{job_id}",
        summary="Append live execution log chunks for a leased job",
    )
    async def append_worker_logs(
        worker_id: str,
        job_id: str,
        chunks: list[LogChunk],
        coord: Annotated[SliceLeaseCoordinator, Depends(_get_coord)],
    ) -> dict[str, Any]:
        total = await coord.append_log_chunks(job_id, chunks)
        return {
            "status": "ok",
            "worker_id": worker_id,
            "job_id": job_id,
            "total_chunks": total,
        }

    # 5. Worker Pool Stats
    @router.get(
        "/worker/stats",
        summary="Get active worker pool capacity and queue depth metrics",
    )
    def worker_pool_stats(
        coord: Annotated[SliceLeaseCoordinator, Depends(_get_coord)],
    ) -> dict[str, int]:
        return {
            "active_workers": coord.active_worker_count,
            "pending_slices": coord.pending_count,
            "active_leases": coord.active_lease_count,
        }

    return router


__all__ = [
    "create_worker_pool_router",
    "get_lease_coordinator",
]
