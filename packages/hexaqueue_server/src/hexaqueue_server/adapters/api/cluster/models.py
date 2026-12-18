"""Cluster queue stats, fair-share hierarchy, DLQ, collateral, and budget REST endpoints.

Notes/Architectural Intent:
    Surfaces system-wide operational metrics, fair-share deficit accounting,
    dead-letter queue inspection for unrecoverable failures, and cost/budget settlement.
"""

import asyncio
import os
from typing import Any

from fastapi import (
    HTTPException,
    Request,
    status,
)
from hexastack_core.ports.container import ContainerPort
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
    PurgeUnusedCollateralCommand,
)
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationOwnershipScope,
    NotificationRoutingConfig,
    NotificationTrigger,
)
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_core.domain.settings import (
    SettingNamespace,
    SettingSource,
    resolve_precedence_mode,
)
from hexaqueue_core.ports.settings import ClusterSettingsPort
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
                owner=user_id or "default",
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
