"""Cluster queue stats, fair-share hierarchy, DLQ, collateral, and budget REST endpoints.

Notes/Architectural Intent:
    Surfaces system-wide operational metrics, fair-share deficit accounting,
    dead-letter queue inspection for unrecoverable failures, and cost/budget settlement.
"""

import os
import threading
import time
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_fastapi.adapters.dependencies import get_pipeline

from hexaqueue_core.domain.cqrs import (
    ClusterMetricsReport,
    ClusterStatsReport,
    GetClusterMetricsQuery,
    GetClusterScalingQuery,
    GetFairShareTreeQuery,
    GetNotificationSettingsQuery,
    GetQueueStatsQuery,
    GetUserNotificationPreferencesQuery,
    ReconcileCapacityCommand,
    SendTestNotificationCommand,
    SetClusterIntakeCommand,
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
    NotificationRoutingConfig,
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
)
from hexaqueue_core.ports.infra_logs import InfraLogQueryPort
from hexaqueue_server.adapters.api.auth import (
    get_auth_context,
    get_authz_context,
    require_permission,
)
from hexaqueue_server.adapters.api.cluster.collateral_routes import (
    register_collateral_routes,
)
from hexaqueue_server.adapters.api.cluster.models import (
    ClusterIntakeUpdateRequest,
    CollateralGcUpdateRequest,
    NotificationSettingsUpdateRequest,
    NotificationTestRequest,
    UserNotificationPreferencesUpdateRequest,
    _env_defaults_for_namespace,
    _persist_notification_settings,
    _persist_user_notification_preferences,
    _resolve_settings_port,
    _sync_and_persist_cluster_intake,
)
from hexaqueue_server.adapters.api.common import _dispatch
from hexaqueue_server.adapters.cloud.oci_logs import OciInfraLogQueryAdapter


class _StatsSwrCache:
    """Short-TTL single-flight cache with stale-while-revalidate and 503 shedding."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cached: tuple[float, ClusterStatsReport] | None = None
        self._in_flight = False
        try:
            self._ttl = max(
                0.0, float(os.environ.get("HEXAQUEUE_STATS_CACHE_TTL_SECONDS", "2.0"))
            )
        except ValueError:
            self._ttl = 2.0

    def get_or_fetch(
        self,
        pipeline: ExecutionPipeline,
        user_id: str,
        is_elevated: bool,
    ) -> ClusterStatsReport:
        now = time.monotonic()
        with self._lock:
            if self._cached is not None and (now - self._cached[0]) < self._ttl:
                return self._cached[1]
            if self._in_flight:
                if self._cached is not None:
                    return self._cached[1]
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Cluster statistics refresh already in progress.",
                    headers={"Retry-After": "2"},
                )
            self._in_flight = True
        try:
            qry = GetQueueStatsQuery(user_id=user_id, elevate=is_elevated)
            result = _dispatch(pipeline, qry)
            with self._lock:
                self._cached = (time.monotonic(), result)
            return result
        finally:
            with self._lock:
                self._in_flight = False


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

    # 2. Cluster Queue Statistics (short-TTL cache + single-flight SWR + 503 shedding)
    stats_cache = _StatsSwrCache()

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
        return stats_cache.get_or_fetch(pipeline, user_id, is_elevated)

    register_collateral_routes(router)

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
        "/cluster/maintenance",
        summary="List recent cluster restart and maintenance windows",
    )
    def list_maintenance_windows(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> dict[str, Any]:
        windows: list[dict[str, Any]] = list(
            getattr(request.app.state, "maintenance_windows", [])
        )
        return {"windows": windows[-limit:]}

    @router.post(
        "/cluster/maintenance",
        summary="Record or close a cluster restart/maintenance window",
    )
    def record_maintenance_window(
        request: Request,
        body: Annotated[dict[str, Any], Body(...)],
        authz: Annotated[
            AuthzContext,
            Depends(
                require_permission(
                    Permission.CLUSTER_INTAKE_WRITE, resource_type="cluster"
                )
            ),
        ],
    ) -> dict[str, Any]:
        windows: list[dict[str, Any]] = list(
            getattr(request.app.state, "maintenance_windows", [])
        )
        started_at = str(body.get("started_at") or datetime.now(UTC).isoformat())
        ended_at = body.get("ended_at")
        entry: dict[str, Any] = {
            "started_at": started_at,
            "ended_at": str(ended_at) if ended_at is not None else None,
            "mode": str(body.get("mode") or "drain"),
            "reason": str(body.get("reason") or "cluster restart"),
            "initiated_by": authz.principal_id,
        }
        updated = False
        for idx in range(len(windows) - 1, -1, -1):
            if windows[idx].get("started_at") == started_at:
                windows[idx] = entry
                updated = True
                break
        if not updated:
            windows.append(entry)
        request.app.state.maintenance_windows = windows[-100:]
        return entry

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
