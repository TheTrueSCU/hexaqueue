"""Cluster queue stats, fair-share hierarchy, DLQ, collateral, and budget REST endpoints.

Notes/Architectural Intent:
    Surfaces system-wide operational metrics, fair-share deficit accounting,
    dead-letter queue inspection for unrecoverable failures, and cost/budget settlement.
"""

import hashlib
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    status,
)
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_fastapi.adapters.dependencies import get_pipeline

from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralGcSettingsStatus,
)
from hexaqueue_core.domain.cqrs import (
    DeadLetterQueueReport,
    DeleteCollateralCommand,
    EvictExpiredCollateralCommand,
    FindCollateralByChecksumQuery,
    GetCollateralBundleQuery,
    GetCollateralDownloadUrlQuery,
    GetDeadLetterQueueQuery,
    ListCollateralQuery,
    PinCollateralCommand,
    PromoteCollateralCommand,
    PurgeUnusedCollateralResult,
    RegisterCollateralCommand,
    SettleBudgetCommand,
    UnpinCollateralCommand,
)
from hexaqueue_server.adapters.api.auth import (
    get_auth_context,
)
from hexaqueue_server.adapters.api.cluster.models import (
    CollateralGcUpdateRequest,
    PurgeUnusedCollateralRequest,
    _apply_collateral_gc_update,
    _build_collateral_gc_status,
    _build_purge_unused_command,
    _current_collateral_gc_config,
    _stage_collateral_serialized,
)
from hexaqueue_server.adapters.api.common import _dispatch


def register_collateral_routes(router: APIRouter) -> None:
    """Register collateral registry, GC, budget, and DLQ routes."""

    # 3. Collateral Ingestion & Lifecycle
    @router.post(
        "/collateral/upload",
        response_model=CollateralBundle,
        summary="Register and stage collateral artifact",
    )
    def register_collateral(
        cmd: RegisterCollateralCommand,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> CollateralBundle:
        user_id, is_elevated = auth
        effective_cmd = RegisterCollateralCommand(
            name=cmd.name,
            version=cmd.version,
            checksum_sha256=cmd.checksum_sha256,
            size_bytes=cmd.size_bytes,
            tier=cmd.tier,
            kind=cmd.kind,
            target_path=cmd.target_path,
            ttl_seconds=cmd.ttl_seconds,
            user_id=user_id,
            elevate=is_elevated,
        )
        return _dispatch(pipeline, effective_cmd)

    @router.post(
        "/collateral/stage",
        response_model=CollateralBundle,
        summary="Stream and stage raw collateral binary payload directly into CAS",
    )
    async def stage_collateral_stream(
        request: Request,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
        x_collateral_name: Annotated[str | None, Header()] = None,
        x_collateral_sha256: Annotated[str | None, Header()] = None,
    ) -> CollateralBundle:
        """Receive octet-stream payload, register collateral, stage bytes, and promote to approved CAS."""
        user_id, _ = auth
        collateral_svc = getattr(
            getattr(pipeline, "service", None), "collateral_service", None
        )
        if collateral_svc is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Collateral service adapter is not available on execution pipeline",
            )

        filename = x_collateral_name or "workspace.tar.gz"
        body_bytes = await request.body()

        actual_sha = hashlib.sha256(body_bytes).hexdigest()
        if x_collateral_sha256 and x_collateral_sha256.lower().strip() != actual_sha:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Checksum mismatch: header declared {x_collateral_sha256} but body evaluated to {actual_sha}",
            )

        return await _stage_collateral_serialized(
            request=request,
            collateral_svc=collateral_svc,
            user_id=user_id,
            filename=filename,
            actual_sha=actual_sha,
            body_bytes=body_bytes,
        )

    @router.get(
        "/collateral/checksum/{sha256_checksum}",
        response_model=CollateralBundle | None,
        summary="Find approved or in-flight collateral by SHA-256 CAS digest",
    )
    def find_collateral_by_checksum(
        sha256_checksum: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> CollateralBundle | None:
        user_id, is_elevated = auth
        qry = FindCollateralByChecksumQuery(
            sha256_checksum=sha256_checksum, user_id=user_id, elevate=is_elevated
        )
        return _dispatch(pipeline, qry)

    @router.get(
        "/collateral",
        response_model=list[CollateralBundle],
        summary="List collateral bundles visible to the authenticated caller",
    )
    def list_collateral_bundles(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> list[CollateralBundle]:
        user_id, is_elevated = auth
        qry = ListCollateralQuery(user_id=user_id, elevate=is_elevated)
        return _dispatch(pipeline, qry)

    @router.get(
        "/collateral/gc",
        response_model=CollateralGcSettingsStatus,
        dependencies=[Depends(get_auth_context)],
        summary="Read active CAS collateral garbage collection config and drift metadata",
    )
    async def get_collateral_gc_config(
        request: Request,
    ) -> CollateralGcSettingsStatus:
        current_cfg = _current_collateral_gc_config(request)
        return await _build_collateral_gc_status(request, current_cfg)

    @router.put(
        "/collateral/gc",
        response_model=CollateralGcSettingsStatus,
        summary="Update, persist, and hot-reconfigure CAS collateral GC settings (admin only)",
    )
    async def update_collateral_gc_config(
        request: Request,
        body: CollateralGcUpdateRequest,
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> CollateralGcSettingsStatus:
        actor_id, is_elevated = auth
        if not is_elevated:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Administrative elevation required to update collateral GC settings.",
            )
        return await _apply_collateral_gc_update(request, body, actor_id)

    @router.get(
        "/collateral/{collateral_id}",
        response_model=CollateralBundle,
        summary="Retrieve collateral bundle metadata",
    )
    def get_collateral_bundle(
        collateral_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> CollateralBundle:
        user_id, is_elevated = auth
        qry = GetCollateralBundleQuery(
            collateral_id=collateral_id, user_id=user_id, elevate=is_elevated
        )
        return _dispatch(pipeline, qry)

    @router.get(
        "/collateral/{collateral_id}/download",
        response_model=dict[str, str],
        summary="Vend direct presigned download URL for approved collateral",
    )
    def get_collateral_download_url(
        collateral_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> dict[str, str]:
        user_id, is_elevated = auth
        qry = GetCollateralDownloadUrlQuery(
            collateral_id=collateral_id, user_id=user_id, elevate=is_elevated
        )
        url = _dispatch(pipeline, qry)
        return {"download_url": url}

    @router.post(
        "/collateral/{collateral_id}/pin",
        response_model=CollateralBundle,
        summary="Pin collateral bundle against eviction",
    )
    def pin_collateral(
        collateral_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> CollateralBundle:
        user_id, is_elevated = auth
        cmd = PinCollateralCommand(
            collateral_id=collateral_id, user_id=user_id, elevate=is_elevated
        )
        return _dispatch(pipeline, cmd)

    @router.post(
        "/collateral/{collateral_id}/unpin",
        response_model=CollateralBundle,
        summary="Unpin collateral bundle to permit reclamation",
    )
    def unpin_collateral(
        collateral_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> CollateralBundle:
        user_id, is_elevated = auth
        cmd = UnpinCollateralCommand(
            collateral_id=collateral_id, user_id=user_id, elevate=is_elevated
        )
        return _dispatch(pipeline, cmd)

    @router.post(
        "/collateral/{collateral_id}/promote",
        response_model=CollateralBundle,
        summary="Promote TEMPORARY collateral bundle to PERMANENT retention tier",
    )
    def promote_collateral(
        collateral_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> CollateralBundle:
        user_id, is_elevated = auth
        cmd = PromoteCollateralCommand(
            collateral_id=collateral_id, user_id=user_id, elevate=is_elevated
        )
        return _dispatch(pipeline, cmd)

    @router.delete(
        "/collateral/{collateral_id}",
        response_model=dict[str, str],
        summary="Delete an unused collateral bundle from CAS storage",
    )
    def delete_collateral(
        collateral_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> dict[str, str]:
        user_id, is_elevated = auth
        cmd = DeleteCollateralCommand(
            collateral_id=collateral_id, user_id=user_id, elevate=is_elevated
        )
        deleted_id = _dispatch(pipeline, cmd)
        return {"deleted_id": deleted_id}

    @router.post(
        "/collateral/evict",
        response_model=list[str],
        summary="Trigger garbage collection eviction for expired temporary collateral",
    )
    def evict_expired_collateral(
        cmd: EvictExpiredCollateralCommand,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> list[str]:
        user_id, is_elevated = auth
        effective_cmd = EvictExpiredCollateralCommand(
            max_age_seconds=cmd.max_age_seconds,
            high_watermark_bytes=cmd.high_watermark_bytes,
            user_id=user_id,
            elevate=is_elevated,
        )
        return _dispatch(pipeline, effective_cmd)

    @router.post(
        "/collateral/purge-unused",
        response_model=PurgeUnusedCollateralResult,
        summary="Purge unused temporary collateral bundles from CAS storage",
    )
    def purge_unused_collateral(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
        req: PurgeUnusedCollateralRequest | None = None,
    ) -> PurgeUnusedCollateralResult:
        user_id, is_elevated = auth
        return _dispatch(
            pipeline,
            _build_purge_unused_command(user_id, is_elevated, req),
        )

    # 4. Budget Settlement
    @router.post(
        "/budget/settle",
        response_model=dict[str, Any],
        summary="Settle project compute consumption",
    )
    def settle_budget(
        cmd: SettleBudgetCommand,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> dict[str, Any]:
        user_id, is_elevated = auth
        effective_cmd = SettleBudgetCommand(
            project_id=cmd.project_id,
            amount_cents=cmd.amount_cents,
            reservation_id=cmd.reservation_id,
            actual_credits=cmd.actual_credits,
            user_id=user_id,
            elevate=is_elevated,
        )
        return _dispatch(pipeline, effective_cmd)

    # 5. Dead-Letter Queue (DLQ) Records
    @router.get(
        "/dlq",
        response_model=DeadLetterQueueReport,
        summary="Retrieve dead-lettered job failure records",
    )
    def get_dead_letters(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
        limit: Annotated[int, Query(ge=1, le=1000)] = 50,
    ) -> DeadLetterQueueReport:
        user_id, is_elevated = auth
        qry = GetDeadLetterQueueQuery(limit=limit, user_id=user_id, elevate=is_elevated)
        return _dispatch(pipeline, qry)
