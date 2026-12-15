"""Cluster queue stats, fair-share hierarchy, DLQ, collateral, and budget REST endpoints.

Notes/Architectural Intent:
    Surfaces system-wide operational metrics, fair-share deficit accounting,
    dead-letter queue inspection for unrecoverable failures, and cost/budget settlement.
"""

import asyncio
import hashlib
import os
from datetime import datetime
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Body,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from hexastack_core.ports.container import ContainerPort
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_fastapi.adapters.dependencies import get_pipeline
from pydantic import BaseModel, ConfigDict, Field, field_validator

from hexaqueue_collateral.domain.models import IngestionRequest
from hexaqueue_collateral.infra.gc import CollateralGcRunner
from hexaqueue_collateral.ports.service import CollateralServicePort
from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralGcSettingsStatus,
    CollateralState,
)
from hexaqueue_core.domain.cqrs import (
    ClusterMetricsReport,
    ClusterStatsReport,
    DeadLetterQueueReport,
    DeleteCollateralCommand,
    EvictExpiredCollateralCommand,
    FindCollateralByChecksumQuery,
    GetClusterMetricsQuery,
    GetClusterScalingQuery,
    GetCollateralBundleQuery,
    GetCollateralDownloadUrlQuery,
    GetDeadLetterQueueQuery,
    GetFairShareTreeQuery,
    GetNotificationSettingsQuery,
    GetQueueStatsQuery,
    GetUserNotificationPreferencesQuery,
    ListCollateralQuery,
    PinCollateralCommand,
    PromoteCollateralCommand,
    PurgeUnusedCollateralCommand,
    PurgeUnusedCollateralResult,
    ReconcileCapacityCommand,
    RegisterCollateralCommand,
    SendTestNotificationCommand,
    SetClusterIntakeCommand,
    SettleBudgetCommand,
    UnpinCollateralCommand,
    UpdateNotificationSettingsCommand,
    UpdateUserNotificationPreferencesCommand,
)
from hexaqueue_core.domain.explainability import FairShareTreeReport
from hexaqueue_core.domain.infra_logs import (
    InfraLogQuery,
    InfraLogQueryResult,
    InfraLogSource,
)
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationOwnershipScope,
    NotificationRoutingConfig,
    NotificationTrigger,
    UserNotificationPreferences,
)
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_core.domain.rbac import (
    AuthzContext,
    Permission,
    redact_native_csp_fields,
)
from hexaqueue_core.domain.settings import (
    ResolvedNamespaceSettings,
    SettingNamespace,
    SettingSource,
    resolve_precedence_mode,
)
from hexaqueue_core.ports.infra_logs import InfraLogQueryPort
from hexaqueue_core.ports.settings import ClusterSettingsPort
from hexaqueue_server.adapters.api.auth import (
    get_auth_context,
    get_authz_context,
    require_permission,
)
from hexaqueue_server.adapters.api.common import _dispatch
from hexaqueue_server.adapters.cloud.oci_logs import OciInfraLogQueryAdapter
from hexaqueue_server.domain.autoscaler import CreditPacingPolicy
from hexaqueue_server.domain.config import CollateralGcConfig, ServerConfig
from hexaqueue_server.domain.lease_coordinator import SliceLeaseCoordinator


def _resolve_settings_port(request: Request) -> ClusterSettingsPort:
    """Resolve ClusterSettingsPort from application DI container."""
    di: ContainerPort | None = getattr(request.app.state, "container", None)
    if di is None or ClusterSettingsPort not in di:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ClusterSettingsPort is not configured on this server.",
        )
    return di.resolve(ClusterSettingsPort)


def _get_collateral_stage_lock(request: Request, sha256: str) -> asyncio.Lock:
    """Return a per-checksum asyncio lock stored on application state."""
    locks: dict[str, asyncio.Lock] | None = getattr(
        request.app.state, "_collateral_stage_locks", None
    )
    if locks is None:
        locks = {}
        request.app.state._collateral_stage_locks = locks
    lock = locks.get(sha256)
    if lock is None:
        lock = asyncio.Lock()
        locks[sha256] = lock
    return lock


async def _notify_coordinator_collateral_ready(request: Request) -> None:
    """Wake lease coordinator workers when collateral reaches APPROVED."""
    di: ContainerPort | None = getattr(request.app.state, "container", None)
    if di is None or SliceLeaseCoordinator not in di:
        return
    coordinator = di.resolve(SliceLeaseCoordinator)
    notify_fn = getattr(coordinator, "notify_collateral_ready", None)
    if callable(notify_fn):
        await notify_fn()


async def _stage_collateral_serialized(
    request: Request,
    collateral_svc: Any,
    user_id: str,
    filename: str,
    actual_sha: str,
    body_bytes: bytes,
) -> CollateralBundle:
    """Serialize collateral staging per SHA-256 so concurrent uploads share one bundle."""
    lock = _get_collateral_stage_lock(request, actual_sha)
    async with lock:
        existing = await collateral_svc.find_by_checksum(actual_sha)
        if existing is not None and existing.state == CollateralState.APPROVED:
            return existing

        if existing is not None:
            bundle = existing
        else:
            req = IngestionRequest(
                filename=filename,
                job_id=user_id,
                sha256_checksum=actual_sha,
                size_bytes=len(body_bytes),
            )
            desc = await collateral_svc.register(req)
            bundle = desc.bundle

        if bundle.state == CollateralState.REGISTERED:
            bundle = await collateral_svc.stage_file(bundle.id, body_bytes)
        if bundle.state == CollateralState.UPLOADED:
            bundle = await collateral_svc.process_quarantine(bundle.id)

        if bundle.state == CollateralState.APPROVED:
            await _notify_coordinator_collateral_ready(request)
        return bundle


class ClusterIntakeUpdateRequest(BaseModel):
    """Request payload for toggling cluster job intake state."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    accepting_jobs: bool = Field(
        description="Whether the cluster should accept new jobs"
    )
    reason: str | None = Field(
        default=None, description="Optional operator reason when pausing intake"
    )


class NotificationSettingsUpdateRequest(BaseModel):
    """Request payload for updating category-routed Apprise notification settings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ops_critical: list[str] = Field(
        default_factory=list, description="Critical ops alert URLs"
    )
    ops_info: list[str] = Field(
        default_factory=list, description="Informational ops alert URLs"
    )
    budget: list[str] = Field(default_factory=list, description="Budget alert URLs")
    runs_default: list[str] = Field(
        default_factory=list, description="Default run/job fallback URLs"
    )
    cooldown_seconds: float = Field(
        default=300.0, ge=0.0, description="Deduplication cooldown in seconds"
    )
    run_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.ERRORS,
        description="Default lifecycle triggers for runs_default run-level alerts",
    )
    job_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.NONE,
        description="Default lifecycle triggers for runs_default job-level alerts",
    )
    ops_info_enabled: bool = Field(
        default=True,
        description="Whether informational operational alerts (ops_info) are dispatched",
    )

    @field_validator("run_triggers", "job_triggers", mode="before")
    @classmethod
    def _parse_triggers(cls, value: Any) -> NotificationTrigger:
        return NotificationTrigger.parse(value)


class UserNotificationPreferencesUpdateRequest(BaseModel):
    """Request payload for updating personal notification filter preferences."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = Field(default=True, description="Enable personal notifications")
    targets: list[str] = Field(
        default_factory=list, description="Personal Apprise destination URIs"
    )
    run_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.TERMINAL,
        description="Bitwise lifecycle triggers for run-level alerts",
    )
    job_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.NONE,
        description="Bitwise lifecycle triggers for job-level alerts",
    )
    ownership_scope: NotificationOwnershipScope = Field(
        default=NotificationOwnershipScope.MINE,
        description="Ownership scope filter (mine, project, all)",
    )
    project_ids: list[str] = Field(
        default_factory=list,
        description="Project IDs matched when ownership_scope is 'project'",
    )
    owner_ids: list[str] = Field(
        default_factory=list,
        description="Explicit owner IDs to follow in addition to user_id",
    )

    @field_validator("run_triggers", "job_triggers", mode="before")
    @classmethod
    def _parse_triggers(cls, value: Any) -> NotificationTrigger:
        return NotificationTrigger.parse(value)


class NotificationTestRequest(BaseModel):
    """Request payload for sending a synthetic test notification."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: NotificationAlertCategory = Field(
        default=NotificationAlertCategory.OPS_CRITICAL,
        description="Target routing category to test",
    )
    message: str | None = Field(
        default=None, description="Optional custom test message body"
    )


def _env_defaults_for_namespace(namespace: str) -> dict[str, Any]:
    """Compute startup env defaults for well-known settings namespaces."""
    if namespace == SettingNamespace.BUDGET:
        env_policy = CreditPacingPolicy.from_env()
        return env_policy.model_dump(mode="json") if env_policy is not None else {}
    if namespace == SettingNamespace.COLLATERAL_GC:
        return CollateralGcConfig.from_env().model_dump(mode="json")
    if namespace == SettingNamespace.INTAKE:
        raw_accept = os.environ.get("HEXAQUEUE_ACCEPTING_JOBS", "true").strip().lower()
        accepting = raw_accept not in {"0", "false", "no", "off"}
        raw_reason = os.environ.get("HEXAQUEUE_INTAKE_PAUSE_REASON", "").strip()
        return {
            "accepting_jobs": accepting,
            "reason": None if accepting else (raw_reason or None),
        }
    if namespace == SettingNamespace.NOTIFICATIONS:
        return NotificationRoutingConfig.from_env().model_dump(mode="json")
    return {}


class CollateralGcUpdateRequest(BaseModel):
    """Request payload for ``PUT /v1/collateral/gc`` runtime configuration updates."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool | None = Field(
        default=None, description="Enable or disable background CollateralGcRunner"
    )
    interval_seconds: float | None = Field(
        default=None, gt=0.0, description="Sweep interval in seconds"
    )
    max_age_seconds: int | None = Field(
        default=None, ge=1, description="Default temporary bundle TTL in seconds"
    )
    clear_max_age: bool = Field(
        default=False, description="Clear max_age_seconds to None"
    )
    high_watermark_bytes: int | None = Field(
        default=None, ge=1, description="Optional temporary storage ceiling in bytes"
    )
    clear_high_watermark: bool = Field(
        default=False, description="Clear high_watermark_bytes to None"
    )


def _base_collateral_gc_config(request: Request) -> CollateralGcConfig:
    """Resolve startup TOML + env baseline CollateralGcConfig from app state."""
    server_cfg: ServerConfig | None = getattr(request.app.state, "server_config", None)
    if server_cfg is not None:
        return server_cfg.collateral_gc
    return CollateralGcConfig.from_env()


def _current_collateral_gc_config(request: Request) -> CollateralGcConfig:
    """Resolve currently active CollateralGcConfig from app state."""
    active: CollateralGcConfig | None = getattr(
        request.app.state, "collateral_gc_config", None
    )
    if active is not None:
        return active
    return _base_collateral_gc_config(request)


async def _build_collateral_gc_status(
    request: Request,
    cfg: CollateralGcConfig,
) -> CollateralGcSettingsStatus:
    """Assemble CollateralGcSettingsStatus combining live runner state and metadata."""
    gc_runner: CollateralGcRunner | None = getattr(
        request.app.state, "collateral_gc_runner", None
    )
    runner_active = bool(gc_runner is not None and gc_runner.is_running)
    di: ContainerPort | None = getattr(request.app.state, "container", None)
    if di is not None and ClusterSettingsPort in di:
        settings_port = di.resolve(ClusterSettingsPort)
        env_defaults = _base_collateral_gc_config(request).model_dump(mode="json")
        resolved = await settings_port.resolve_namespace(
            SettingNamespace.COLLATERAL_GC,
            env_defaults,
            mask_secrets=True,
        )
        effective_cfg = (
            CollateralGcConfig.model_validate(resolved.values)
            if resolved.source == SettingSource.PERSISTED and resolved.values
            else cfg
        )
        return CollateralGcSettingsStatus(
            enabled=effective_cfg.enabled,
            interval_seconds=effective_cfg.interval_seconds,
            max_age_seconds=effective_cfg.max_age_seconds,
            high_watermark_bytes=effective_cfg.high_watermark_bytes,
            runner_active=runner_active,
            source=resolved.source,
            precedence=resolved.precedence,
            config_drift=resolved.config_drift,
            has_persisted_override=resolved.has_persisted_override,
            updated_at=resolved.updated_at,
            updated_by=resolved.updated_by,
        )
    return CollateralGcSettingsStatus(
        enabled=cfg.enabled,
        interval_seconds=cfg.interval_seconds,
        max_age_seconds=cfg.max_age_seconds,
        high_watermark_bytes=cfg.high_watermark_bytes,
        runner_active=runner_active,
        source=SettingSource.ENV,
        precedence=resolve_precedence_mode(),
    )


def _merge_collateral_gc_config(
    current: CollateralGcConfig,
    body: CollateralGcUpdateRequest,
) -> CollateralGcConfig:
    """Merge partial PUT /v1/collateral/gc fields onto current CollateralGcConfig."""
    fields_set = body.model_fields_set
    enabled = current.enabled if body.enabled is None else body.enabled
    interval = (
        current.interval_seconds
        if body.interval_seconds is None
        else body.interval_seconds
    )
    if body.clear_max_age or (
        "max_age_seconds" in fields_set and body.max_age_seconds is None
    ):
        max_age: int | None = None
    elif body.max_age_seconds is not None:
        max_age = body.max_age_seconds
    else:
        max_age = current.max_age_seconds

    if body.clear_high_watermark or (
        "high_watermark_bytes" in fields_set and body.high_watermark_bytes is None
    ):
        watermark: int | None = None
    elif body.high_watermark_bytes is not None:
        watermark = body.high_watermark_bytes
    else:
        watermark = current.high_watermark_bytes

    return CollateralGcConfig(
        enabled=enabled,
        interval_seconds=interval,
        max_age_seconds=max_age,
        high_watermark_bytes=watermark,
    )


async def _apply_collateral_gc_update(
    request: Request,
    body: CollateralGcUpdateRequest,
    actor_id: str,
) -> CollateralGcSettingsStatus:
    """Persist updated CollateralGcConfig and hot-reconfigure the live runner."""
    current_cfg = _current_collateral_gc_config(request)
    new_cfg = _merge_collateral_gc_config(current_cfg, body)
    request.app.state.collateral_gc_config = new_cfg

    di: ContainerPort | None = getattr(request.app.state, "container", None)
    if di is not None and ClusterSettingsPort in di:
        settings_port = di.resolve(ClusterSettingsPort)
        env_defaults = _base_collateral_gc_config(request).model_dump(mode="json")
        await settings_port.save_namespace(
            SettingNamespace.COLLATERAL_GC,
            new_cfg.model_dump(mode="json"),
            env_defaults=env_defaults,
            updated_by=actor_id,
        )

    gc_runner: CollateralGcRunner | None = getattr(
        request.app.state, "collateral_gc_runner", None
    )
    if gc_runner is not None:
        await gc_runner.reconfigure(
            enabled=new_cfg.enabled,
            interval_seconds=new_cfg.interval_seconds,
            max_age_seconds=new_cfg.max_age_seconds,
            high_watermark_bytes=new_cfg.high_watermark_bytes,
        )
    elif di is not None and CollateralServicePort in di:
        collateral_svc = di.resolve(CollateralServicePort)
        gc_runner = CollateralGcRunner(
            service=collateral_svc,
            interval_seconds=new_cfg.interval_seconds,
            max_age_seconds=new_cfg.max_age_seconds,
            high_watermark_bytes=new_cfg.high_watermark_bytes,
        )
        if new_cfg.enabled:
            await gc_runner.start()
        request.app.state.collateral_gc_runner = gc_runner

    return await _build_collateral_gc_status(request, new_cfg)


async def _persist_notification_settings(
    request: Request,
    body: NotificationSettingsUpdateRequest,
    actor_id: str,
) -> None:
    """Persist notification routing settings under SettingNamespace.NOTIFICATIONS."""
    di: ContainerPort | None = getattr(request.app.state, "container", None)
    if di is None or ClusterSettingsPort not in di:
        return
    settings_port = di.resolve(ClusterSettingsPort)
    await settings_port.save_namespace(
        SettingNamespace.NOTIFICATIONS,
        body.model_dump(mode="json"),
        env_defaults=_env_defaults_for_namespace(SettingNamespace.NOTIFICATIONS),
        updated_by=actor_id,
    )


async def _persist_user_notification_preferences(
    request: Request,
    prefs: UserNotificationPreferencesUpdateRequest,
    user_id: str,
) -> None:
    """Persist per-user notification preferences under ``notifications:user:<user_id>``."""
    di: ContainerPort | None = getattr(request.app.state, "container", None)
    if di is None or ClusterSettingsPort not in di:
        return
    settings_port = di.resolve(ClusterSettingsPort)
    payload = prefs.model_dump(mode="json")
    payload["user_id"] = user_id
    await settings_port.save_namespace(
        f"notifications:user:{user_id}",
        payload,
        env_defaults={},
        updated_by=user_id,
    )


async def _sync_and_persist_cluster_intake(
    request: Request,
    body: ClusterIntakeUpdateRequest,
    snapshot: ClusterScalingSnapshot,
    actor_id: str,
) -> ClusterScalingSnapshot:
    """Sync intake state to DI coordinator if unbound and persist to ClusterSettingsPort."""
    di: ContainerPort | None = getattr(request.app.state, "container", None)
    if di is None:
        return snapshot
    if SliceLeaseCoordinator in di:
        coord = di.resolve(SliceLeaseCoordinator)
        expected_reason = None if body.accepting_jobs else body.reason
        if (
            coord.accepting_jobs != body.accepting_jobs
            or coord.intake_pause_reason != expected_reason
        ):
            coord.set_intake_state(body.accepting_jobs, reason=body.reason)
            snapshot = await coord.get_scaling_snapshot()
    if ClusterSettingsPort in di:
        settings_port = di.resolve(ClusterSettingsPort)
        await settings_port.save_namespace(
            SettingNamespace.INTAKE,
            {
                "accepting_jobs": snapshot.accepting_jobs,
                "reason": snapshot.intake_pause_reason,
            },
            env_defaults=_env_defaults_for_namespace(SettingNamespace.INTAKE),
            updated_by=actor_id,
        )
    return snapshot


class PurgeUnusedCollateralRequest(BaseModel):
    """Request body for ``POST /v1/collateral/purge-unused``."""

    all_owners: bool = Field(
        default=False,
        description="Purge unused temporary bundles across all owners (admin only)",
    )
    dry_run: bool = Field(
        default=False,
        description="When true, return eligible bundles and bytes without deleting",
    )
    target_user_id: str | None = Field(
        default=None,
        description="Optional target owner whose unused temporary bundles to purge",
    )


def _build_purge_unused_command(
    user_id: str,
    is_elevated: bool,
    req: PurgeUnusedCollateralRequest | None,
) -> PurgeUnusedCollateralCommand:
    """Build PurgeUnusedCollateralCommand from auth context and optional request body."""
    if req is None:
        return PurgeUnusedCollateralCommand(user_id=user_id, elevate=is_elevated)
    return PurgeUnusedCollateralCommand(
        user_id=user_id,
        elevate=is_elevated,
        all_owners=req.all_owners,
        target_user_id=req.target_user_id,
        dry_run=req.dry_run,
    )


def create_cluster_router() -> APIRouter:
    """Construct APIRouter for cluster statistics, fair-share, collateral, budget, and DLQ.

    Returns:
        APIRouter with endpoints for cluster queue statistics, DLQ, and accounting.
    """
    router = APIRouter()

    # 1. Fair-Share Tree
    @router.get(
        "/fairshare",
        response_model=FairShareTreeReport,
        summary="Get fair-share hierarchy tree",
    )
    def get_fairshare_tree(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> FairShareTreeReport:
        user_id, is_elevated = auth
        qry = GetFairShareTreeQuery(requesting_user=user_id, is_admin=is_elevated)
        return _dispatch(pipeline, qry)

    # 2. Cluster Queue Statistics
    @router.get(
        "/stats",
        response_model=ClusterStatsReport,
        summary="Get aggregate cluster queue statistics",
    )
    def get_stats(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> ClusterStatsReport:
        user_id, is_elevated = auth
        qry = GetQueueStatsQuery(user_id=user_id, elevate=is_elevated)
        return _dispatch(pipeline, qry)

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

    # 6. Columnar Cluster Metrics Report
    @router.get(
        "/cluster/metrics",
        response_model=ClusterMetricsReport,
        summary="Retrieve zero-copy columnar cluster hardware utilization and failure trend metrics",
    )
    def get_cluster_metrics(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
        window_hours: int = 24,
        format: str = "json",
    ) -> ClusterMetricsReport | Response:
        user_id, is_elevated = auth
        qry = GetClusterMetricsQuery(
            window_hours=window_hours,
            format=format,
            user_id=user_id,
            elevate=is_elevated,
        )
        res = _dispatch(pipeline, qry)
        if isinstance(res, (bytes, bytearray)):
            media_type = "application/octet-stream"
            if format.lower() in ("arrow_ipc", "arrow"):
                media_type = "application/vnd.apache.arrow.stream"
            elif format.lower() == "parquet":
                media_type = "application/vnd.apache.parquet"
            elif format.lower() == "csv":
                media_type = "text/csv"
            return Response(content=res, media_type=media_type)
        return res

    # 7. Cached Burst-Pool Scaling & Autoscaler State (#218)
    @router.get(
        "/cluster/scaling",
        response_model=ClusterScalingSnapshot,
        summary="Get cached burst-pool scaling state, autoscaler decision, and circuit breaker",
    )
    def get_cluster_scaling(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        authz: Annotated[AuthzContext, Depends(get_authz_context)],
    ) -> Any:
        qry = GetClusterScalingQuery(
            user_id=authz.principal_id, elevate=authz.is_elevated
        )
        result = _dispatch(pipeline, qry)
        if authz.can_inspect_native:
            return result
        raw = result.model_dump() if hasattr(result, "model_dump") else result
        return redact_native_csp_fields(raw, allow_native=False)

    @router.post(
        "/cluster/scaling/reconcile",
        response_model=ClusterScalingSnapshot,
        summary="Trigger immediate burst-pool capacity reconciliation",
    )
    def reconcile_cluster_scaling(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        authz: Annotated[
            AuthzContext,
            Depends(
                require_permission(Permission.NODES_RECONCILE, resource_type="cluster")
            ),
        ],
    ) -> ClusterScalingSnapshot:
        cmd = ReconcileCapacityCommand(
            user_id=authz.principal_id, elevate=authz.is_elevated
        )
        return _dispatch(pipeline, cmd)

    @router.post(
        "/cluster/intake",
        response_model=ClusterScalingSnapshot,
        summary="Pause or resume cluster job intake for maintenance or local-runner fallback",
    )
    async def set_cluster_intake(
        request: Request,
        body: ClusterIntakeUpdateRequest,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        authz: Annotated[
            AuthzContext,
            Depends(
                require_permission(
                    Permission.CLUSTER_INTAKE_WRITE, resource_type="cluster"
                )
            ),
        ],
    ) -> ClusterScalingSnapshot:
        cmd = SetClusterIntakeCommand(
            user_id=authz.principal_id,
            elevate=authz.is_elevated,
            accepting_jobs=body.accepting_jobs,
            reason=body.reason,
        )
        snapshot: ClusterScalingSnapshot = _dispatch(pipeline, cmd)
        return await _sync_and_persist_cluster_intake(
            request, body, snapshot, authz.principal_id
        )

    @router.get(
        "/cluster/notifications/settings",
        response_model=NotificationRoutingConfig,
        summary="Get active category-routed Apprise notification settings (secrets masked)",
    )
    def get_notification_settings(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        authz: Annotated[
            AuthzContext,
            Depends(
                require_permission(
                    Permission.NOTIFICATIONS_READ, resource_type="notifications"
                )
            ),
        ],
    ) -> NotificationRoutingConfig:
        qry = GetNotificationSettingsQuery(
            user_id=authz.principal_id, elevate=authz.is_elevated
        )
        return _dispatch(pipeline, qry)

    @router.put(
        "/cluster/notifications/settings",
        response_model=NotificationRoutingConfig,
        summary="Update and persist category-routed Apprise notification settings",
    )
    async def update_notification_settings(
        request: Request,
        body: NotificationSettingsUpdateRequest,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        authz: Annotated[
            AuthzContext,
            Depends(
                require_permission(
                    Permission.NOTIFICATIONS_WRITE, resource_type="notifications"
                )
            ),
        ],
    ) -> NotificationRoutingConfig:
        cmd = UpdateNotificationSettingsCommand(
            user_id=authz.principal_id,
            elevate=authz.is_elevated,
            ops_critical=body.ops_critical,
            ops_info=body.ops_info,
            budget=body.budget,
            runs_default=body.runs_default,
            cooldown_seconds=body.cooldown_seconds,
            run_triggers=body.run_triggers,
            job_triggers=body.job_triggers,
            ops_info_enabled=body.ops_info_enabled,
        )
        result: NotificationRoutingConfig = _dispatch(pipeline, cmd)
        await _persist_notification_settings(request, body, authz.principal_id)
        return result

    @router.get(
        "/cluster/notifications/preferences",
        response_model=UserNotificationPreferences,
        summary="Get caller's personal notification filter preferences (secrets masked)",
    )
    def get_user_notification_preferences(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> UserNotificationPreferences:
        user_id, is_elevated = auth
        qry = GetUserNotificationPreferencesQuery(user_id=user_id, elevate=is_elevated)
        return _dispatch(pipeline, qry)

    @router.put(
        "/cluster/notifications/preferences",
        response_model=UserNotificationPreferences,
        summary="Update and persist caller's personal notification filter preferences",
    )
    async def update_user_notification_preferences(
        request: Request,
        body: UserNotificationPreferencesUpdateRequest,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> UserNotificationPreferences:
        user_id, is_elevated = auth
        cmd = UpdateUserNotificationPreferencesCommand(
            user_id=user_id,
            elevate=is_elevated,
            enabled=body.enabled,
            targets=body.targets,
            run_triggers=body.run_triggers,
            job_triggers=body.job_triggers,
            ownership_scope=body.ownership_scope,
            project_ids=body.project_ids,
            owner_ids=body.owner_ids,
        )
        result: UserNotificationPreferences = _dispatch(pipeline, cmd)
        await _persist_user_notification_preferences(request, body, user_id)
        return result

    @router.post(
        "/cluster/notifications/test",
        response_model=dict[str, Any],
        summary="Send a synthetic test alert to configured Apprise notification channels",
    )
    def send_test_notification(
        body: NotificationTestRequest,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        authz: Annotated[
            AuthzContext,
            Depends(
                require_permission(
                    Permission.NOTIFICATIONS_WRITE, resource_type="notifications"
                )
            ),
        ],
    ) -> dict[str, Any]:
        cmd = SendTestNotificationCommand(
            user_id=authz.principal_id,
            elevate=authz.is_elevated,
            category=body.category,
            message=body.message,
        )
        return _dispatch(pipeline, cmd)

    @router.get(
        "/cluster/settings",
        response_model=list[ResolvedNamespaceSettings],
        dependencies=[
            Depends(
                require_permission(
                    Permission.CLUSTER_SETTINGS_READ,
                    resource_type="cluster_settings",
                )
            )
        ],
        summary="List resolved runtime cluster settings namespaces with drift status",
    )
    async def list_cluster_settings(
        request: Request,
    ) -> list[ResolvedNamespaceSettings]:
        settings_port = _resolve_settings_port(request)
        records = await settings_port.list_records()
        namespaces = sorted(
            {ns.value for ns in SettingNamespace} | {rec.namespace for rec in records}
        )
        results: list[ResolvedNamespaceSettings] = []
        for ns in namespaces:
            resolved = await settings_port.resolve_namespace(
                ns,
                _env_defaults_for_namespace(ns),
                mask_secrets=True,
            )
            results.append(resolved)
        return results

    @router.get(
        "/cluster/settings/{namespace}",
        response_model=ResolvedNamespaceSettings,
        dependencies=[
            Depends(
                require_permission(
                    Permission.CLUSTER_SETTINGS_READ,
                    resource_type="cluster_settings",
                )
            )
        ],
        summary="Retrieve resolved runtime settings and drift status for a namespace",
    )
    async def get_cluster_settings_namespace(
        request: Request,
        namespace: str,
    ) -> ResolvedNamespaceSettings:
        settings_port = _resolve_settings_port(request)
        return await settings_port.resolve_namespace(
            namespace,
            _env_defaults_for_namespace(namespace),
            mask_secrets=True,
        )

    @router.put(
        "/cluster/settings/{namespace}",
        response_model=ResolvedNamespaceSettings,
        summary="Persist runtime settings override for a namespace",
    )
    async def put_cluster_settings_namespace(
        request: Request,
        namespace: str,
        authz: Annotated[
            AuthzContext,
            Depends(
                require_permission(
                    Permission.CLUSTER_SETTINGS_WRITE,
                    resource_type="cluster_settings",
                )
            ),
        ],
        values: dict[str, Any] = Body(...),
    ) -> ResolvedNamespaceSettings:
        settings_port = _resolve_settings_port(request)
        env_defaults = _env_defaults_for_namespace(namespace)
        await settings_port.save_namespace(
            namespace,
            values,
            env_defaults=env_defaults,
            updated_by=authz.principal_id,
        )
        return await settings_port.resolve_namespace(
            namespace,
            env_defaults,
            mask_secrets=True,
        )

    @router.delete(
        "/cluster/settings/{namespace}",
        response_model=dict[str, Any],
        dependencies=[
            Depends(
                require_permission(
                    Permission.CLUSTER_SETTINGS_WRITE,
                    resource_type="cluster_settings",
                )
            )
        ],
        summary="Reset persisted override for a namespace back to env defaults",
    )
    async def reset_cluster_settings_namespace(
        request: Request,
        namespace: str,
    ) -> dict[str, Any]:
        settings_port = _resolve_settings_port(request)
        removed = await settings_port.reset_namespace(namespace)
        return {
            "namespace": namespace,
            "reset": removed,
            "status": "reset_to_env_defaults",
        }

    _register_authz_whoami_route(router)
    _register_infra_logs_route(router)
    return router


def _resolve_infra_log_query_port(request: Request) -> InfraLogQueryPort:
    """Resolve InfraLogQueryPort from app.state or construct default OCI adapter."""
    port = getattr(request.app.state, "infra_log_query_port", None)
    if isinstance(port, InfraLogQueryPort):
        return port
    return OciInfraLogQueryAdapter()


def _register_infra_logs_route(router: APIRouter) -> None:
    """Register ``GET /cluster/infra-logs`` on the cluster API router."""

    @router.get(
        "/cluster/infra-logs",
        response_model=InfraLogQueryResult,
        summary="Query read-only infrastructure logs (worker journald & subnet flow logs)",
    )
    async def get_cluster_infra_logs(
        request: Request,
        _authz: Annotated[
            AuthzContext,
            Depends(
                require_permission(Permission.LOGS_READ_ANY, resource_type="cluster")
            ),
        ],
        source: InfraLogSource = Query(
            default=InfraLogSource.ALL,
            description="Filter by worker_journal, flow_log, or all",
        ),
        node_id: str | None = Query(
            default=None, description="Optional worker node ID or hostname filter"
        ),
        ip_address: str | None = Query(
            default=None, description="Optional IP address filter"
        ),
        text: str | None = Query(
            default=None, description="Optional plain-text substring filter"
        ),
        since: datetime | None = Query(
            default=None, description="Inclusive UTC start timestamp (ISO 8601)"
        ),
        until: datetime | None = Query(
            default=None, description="Inclusive UTC end timestamp (ISO 8601)"
        ),
        limit: int = Query(default=100, ge=1, le=1000),
    ) -> InfraLogQueryResult:
        try:
            query = InfraLogQuery(
                source=source,
                node_id=node_id,
                ip_address=ip_address,
                text=text,
                since=since,
                until=until,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        port = _resolve_infra_log_query_port(request)
        return await port.query_logs(query)


def _register_authz_whoami_route(router: APIRouter) -> None:
    """Register ``GET /auth/whoami`` on the cluster API router."""

    @router.get(
        "/auth/whoami",
        response_model=dict[str, Any],
        summary="Inspect caller's resolved RBAC roles, bitmask, and granted permissions",
    )
    def whoami_authz(
        authz: Annotated[AuthzContext, Depends(get_authz_context)],
    ) -> dict[str, Any]:
        return {
            "principal_id": authz.principal_id,
            "roles": sorted(authz.roles),
            "role_mask": authz.role_mask,
            "permissions": sorted(authz.permissions),
            "active_role": authz.active_role,
            "token_id": authz.token_id,
            "allowed_queues": (
                sorted(authz.allowed_queues)
                if authz.allowed_queues is not None
                else None
            ),
            "allowed_templates": (
                sorted(authz.allowed_templates)
                if authz.allowed_templates is not None
                else None
            ),
            "max_concurrency": authz.max_concurrency,
        }


__all__ = [
    "ClusterIntakeUpdateRequest",
    "CollateralGcUpdateRequest",
    "create_cluster_router",
    "NotificationSettingsUpdateRequest",
    "NotificationTestRequest",
]
