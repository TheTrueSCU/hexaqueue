"""FastAPI application factory and APIRouter assembly for Hexaqueue Server.

Notes/Architectural Intent:
    Composes individual domain sub-routers into a unified `/v1` prefix router and
    wires container dependencies with the CQRS ExecutionPipeline.
"""

import asyncio
import inspect
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, status
from fastapi.responses import JSONResponse
from hexastack_core.infra.container import create_container
from hexastack_core.ports.container import ContainerPort
from hexastack_core.ports.notification import NotificationPort
from hexastack_core.utils.context import get_correlation_id
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_fastapi.domain.config import (
    ApiDocsMode,
    HealthConfig,
    HexastackFastApiConfig,
)
from hexastack_fastapi.infra import create_fastapi_app

from hexaqueue_collateral.infra.gc import CollateralGcRunner
from hexaqueue_collateral.ports.service import CollateralServicePort
from hexaqueue_core.adapters.security.spiffe import PolicySpiffeAuthorizerAdapter
from hexaqueue_core.domain.notification import (
    NotificationRoutingConfig,
    UserNotificationPreferences,
)
from hexaqueue_core.domain.security import SpiffeAuthorizationPolicy
from hexaqueue_core.domain.settings import SettingNamespace, SettingSource
from hexaqueue_core.infra.notification import NotificationDispatcher
from hexaqueue_core.ports.settings import ClusterSettingsPort
from hexaqueue_server.adapters.api.audit_routes import create_server_audit_router
from hexaqueue_server.adapters.api.auth import (
    create_github_oidc_adapter_from_env,
    get_authz_context,
)
from hexaqueue_server.adapters.api.auth_routes import create_server_auth_router
from hexaqueue_server.adapters.api.budget import create_budget_router
from hexaqueue_server.adapters.api.cluster import create_cluster_router
from hexaqueue_server.adapters.api.jobs import create_jobs_router
from hexaqueue_server.adapters.api.logs import create_logs_router
from hexaqueue_server.adapters.api.metrics import create_metrics_router
from hexaqueue_server.adapters.api.mfa_routes import create_server_mfa_router
from hexaqueue_server.adapters.api.middleware import ZeroTrustBoundaryMiddleware
from hexaqueue_server.adapters.api.nodes import create_nodes_router
from hexaqueue_server.adapters.api.runs import create_runs_router
from hexaqueue_server.adapters.api.teams import create_teams_router
from hexaqueue_server.adapters.api.test_runs import create_test_runs_router
from hexaqueue_server.adapters.api.webhooks import create_webhooks_router
from hexaqueue_server.adapters.api.worker_pool import create_worker_pool_router
from hexaqueue_server.adapters.mcp import mount_mcp_server
from hexaqueue_server.adapters.rbac_store import create_rbac_policy_store
from hexaqueue_server.adapters.security.external_identity import (
    create_external_identity_resolver,
)
from hexaqueue_server.adapters.storage.audit import create_boundary_audit_logger
from hexaqueue_server.domain.autoscaler import (
    BudgetAwareInstancePoolAutoscaler,
    CreditPacingPolicy,
)
from hexaqueue_server.domain.config import (
    CollateralGcConfig,
    ServerConfig,
    ServerInterfaceConfig,
)
from hexaqueue_server.domain.lease_coordinator import SliceLeaseCoordinator
from hexaqueue_server.domain.rbac import AuthzContext
from hexaqueue_server.infra.bootstrap import (
    _resolve_cluster_settings,
    bootstrap_server_container,
)
from hexaqueue_server.ports.controller import SchedulerControllerPort
from hexaqueue_server.ports.storage import SchedulerStoragePort


def create_server_api_router(
    interfaces: ServerInterfaceConfig | None = None,
) -> APIRouter:
    """Construct the FastAPI APIRouter providing unified REST endpoints for Hexaqueue.

    Args:
        interfaces: Optional ServerInterfaceConfig selecting active interface routers.

    Returns:
        APIRouter with active /v1 endpoints bound to CQRS pipeline dispatch.
    """
    cfg = interfaces or ServerInterfaceConfig()
    router = APIRouter(prefix="/v1")
    if cfg.runs:
        router.include_router(create_runs_router())
        router.include_router(create_teams_router())
        router.include_router(create_test_runs_router())
    if cfg.jobs:
        router.include_router(create_jobs_router())
    if cfg.logs:
        router.include_router(create_logs_router())
    if cfg.nodes:
        router.include_router(create_nodes_router())
    if cfg.cluster or cfg.collateral:
        router.include_router(create_cluster_router())
        router.include_router(create_metrics_router())
    if cfg.budget:
        router.include_router(create_budget_router())
    if cfg.webhooks:
        router.include_router(create_webhooks_router())
    if cfg.worker_pool:
        router.include_router(create_worker_pool_router())
    return router


def _register_health_routes(app: FastAPI, di: ContainerPort) -> None:
    """Register /health and capacity-aware /health/ready endpoints on app."""

    def _resolve_readiness() -> dict[str, Any]:
        coord = (
            di.resolve(SliceLeaseCoordinator) if SliceLeaseCoordinator in di else None
        )
        if coord is not None and hasattr(coord, "get_capacity_readiness"):
            return coord.get_capacity_readiness()
        return {
            "accepting_jobs": True,
            "intake_pause_reason": None,
            "capacity_state": "READY",
            "ready": True,
            "active_workers": 0,
            "pending_slices": 0,
            "active_leases": 0,
            "pool_id": None,
            "pool_circuit": {
                "state": "CLOSED",
                "reason": None,
                "retry_after_seconds": 0.0,
                "trip_count": 0,
            },
        }

    @app.get("/health", summary="Cluster health check", tags=["Health"])
    def cluster_health() -> dict[str, Any]:
        total_cores = os.cpu_count() or 1
        provider = os.environ.get("HEXAQUEUE_CSP_PROVIDER", "LOCAL")
        cap = _resolve_readiness()
        return {
            "status": "ok",
            "cores": total_cores,
            "provider": provider,
            "active_workers": cap.get("active_workers", 0),
            "capacity_state": cap.get("capacity_state", "READY"),
            "timestamp": datetime.now(tz=UTC).isoformat(),
            "correlation_id": get_correlation_id(),
        }

    @app.get(
        "/health/ready",
        summary="Capacity-aware cluster readiness check",
        tags=["Health"],
    )
    def cluster_readiness() -> JSONResponse:
        total_cores = os.cpu_count() or 1
        provider = os.environ.get("HEXAQUEUE_CSP_PROVIDER", "LOCAL")
        cap = _resolve_readiness()
        is_ready = bool(cap.get("ready", True))
        payload: dict[str, Any] = {
            "status": "ok" if is_ready else "degraded",
            "cores": total_cores,
            "provider": provider,
            **cap,
            "timestamp": datetime.now(tz=UTC).isoformat(),
            "correlation_id": get_correlation_id(),
        }
        return JSONResponse(
            content=payload,
            status_code=200 if is_ready else 503,
        )


def _require_api_docs_auth(
    authz: AuthzContext = Depends(get_authz_context),
) -> AuthzContext:
    """Fail-closed auth dependency guarding /docs, /redoc, and /openapi.json.

    Notes/Architectural Intent:
        ``get_auth_context`` falls back to ``("default", False)`` in permissive
        local-dev configurations; API documentation routes must reject that
        anonymous sentinel with HTTP 401 so schemas are never leaked publicly.
    """
    if (
        not authz.is_elevated
        and authz.token_id is None
        and authz.principal_id in ("", "default", "anonymous")
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required to access API documentation.",
        )
    return authz


def _build_fastapi_kwargs(
    fastapi_cfg: HexastackFastApiConfig,
    di: ContainerPort,
    effective_pipeline: ExecutionPipeline,
) -> dict[str, Any]:
    """Assemble create_fastapi_app keyword arguments with optional 5xx NotificationPort."""
    kwargs: dict[str, Any] = {
        "config": fastapi_cfg,
        "container": di,
        "pipeline": effective_pipeline,
        "docs_auth_dependency": _require_api_docs_auth,
    }
    if "notification_port" in inspect.signature(create_fastapi_app).parameters:
        notif_port = di.resolve(NotificationPort) if NotificationPort in di else None
        dispatcher = (
            di.resolve(NotificationDispatcher) if NotificationDispatcher in di else None
        )
        if notif_port is not None:
            kwargs["notification_port"] = notif_port
        if dispatcher is not None:
            kwargs["alert_cooldown_seconds"] = dispatcher.routing.cooldown_seconds
    return kwargs


def create_server_app(
    pipeline: ExecutionPipeline | None = None,
    config: ServerConfig | None = None,
    container: ContainerPort | None = None,
) -> FastAPI:
    """Create a fully assembled FastAPI application for Hexaqueue Server.

    Args:
        pipeline: Optional preconfigured CQRS ExecutionPipeline instance.
        config: Optional ServerConfig instance specifying feature flags and interfaces.
        container: Optional preconfigured ContainerPort instance.

    Returns:
        Configured FastAPI application instance.
    """
    server_cfg = config or ServerConfig()
    effective_interfaces = server_cfg.interfaces.apply_feature_flags()
    effective_mcp = server_cfg.mcp.apply_feature_flags()
    server_cfg = server_cfg.model_copy(
        update={"interfaces": effective_interfaces, "mcp": effective_mcp}
    )

    if container is not None:
        di = container
        if pipeline is not None:
            effective_pipeline = pipeline
            di.add_instance(effective_pipeline, declared_class=ExecutionPipeline)
        else:
            effective_pipeline = (
                di.resolve(ExecutionPipeline) if ExecutionPipeline in di else None
            )
            if effective_pipeline is None:
                di = bootstrap_server_container(config=server_cfg, container=di)
                effective_pipeline = di.resolve(ExecutionPipeline)
    elif pipeline is not None:
        effective_pipeline = pipeline
        di = create_container()
        di.add_instance(effective_pipeline, declared_class=ExecutionPipeline)
    else:
        di = bootstrap_server_container(config=server_cfg)
        effective_pipeline = di.resolve(ExecutionPipeline)

    _resolve_cluster_settings(di)

    fastapi_cfg = HexastackFastApiConfig(
        health=HealthConfig(enable=False),
        api_docs_mode=ApiDocsMode.AUTH,
    )
    app = create_fastapi_app(
        **_build_fastapi_kwargs(fastapi_cfg, di, effective_pipeline)
    )
    _register_health_routes(app, di)

    api_router = create_server_api_router(server_cfg.interfaces)
    app.include_router(api_router)
    app.include_router(api_router, prefix="/api")
    app.include_router(create_server_auth_router())
    app.include_router(create_server_mfa_router())
    app.include_router(create_server_audit_router())
    if server_cfg.interfaces.worker_pool:
        app.include_router(create_worker_pool_router())
    if server_cfg.interfaces.mcp and server_cfg.mcp.enabled:
        mount_mcp_server(app, effective_pipeline, config=server_cfg.mcp)
    app.state.server_config = server_cfg
    app.state.collateral_gc_config = server_cfg.collateral_gc
    app.state.collateral_gc_runner = None

    # Initialize zero-trust security state
    if not hasattr(app.state, "audit_logger"):
        app.state.audit_logger = create_boundary_audit_logger()

    if not hasattr(app.state, "spiffe_authorizer"):
        policy = SpiffeAuthorizationPolicy(
            allow_anonymous=server_cfg.security.allow_anonymous,
            allowed_trust_domains=set(server_cfg.security.trust_domains),
        )
        app.state.spiffe_authorizer = PolicySpiffeAuthorizerAdapter(policy)

    if not hasattr(app.state, "github_oidc_verifier"):
        app.state.github_oidc_verifier = create_github_oidc_adapter_from_env()

    if not hasattr(app.state, "external_identity_resolver"):
        app.state.external_identity_resolver = create_external_identity_resolver()

    if not hasattr(app.state, "rbac_store"):
        app.state.rbac_store = create_rbac_policy_store()

    if not hasattr(app.state, "worker_semaphore"):
        total_cores = os.cpu_count() or 4
        app.state.worker_semaphore = asyncio.Semaphore(max(1, total_cores))

    app.add_middleware(ZeroTrustBoundaryMiddleware)
    _attach_server_lifespan(app, di)
    return app


async def _hydrate_budget_settings(di: ContainerPort) -> None:
    """Restore persisted budget strategy onto the autoscaler during startup."""
    settings_port = (
        di.resolve(ClusterSettingsPort) if ClusterSettingsPort in di else None
    )
    autoscaler = (
        di.resolve(BudgetAwareInstancePoolAutoscaler)
        if BudgetAwareInstancePoolAutoscaler in di
        else None
    )
    if settings_port is None or autoscaler is None:
        return
    env_policy = CreditPacingPolicy.from_env()
    env_defaults = env_policy.model_dump(mode="json") if env_policy is not None else {}
    resolved_budget = await settings_port.resolve_namespace(
        SettingNamespace.BUDGET, env_defaults
    )
    if resolved_budget.source == SettingSource.PERSISTED and resolved_budget.values:
        autoscaler.set_credit_pacing(
            CreditPacingPolicy.model_validate(resolved_budget.values)
        )


async def _hydrate_intake_settings(di: ContainerPort) -> None:
    """Restore persisted cluster intake pause state onto the coordinator on startup."""
    settings_port = (
        di.resolve(ClusterSettingsPort) if ClusterSettingsPort in di else None
    )
    coord = di.resolve(SliceLeaseCoordinator) if SliceLeaseCoordinator in di else None
    if settings_port is None or coord is None:
        return
    raw_accept = os.environ.get("HEXAQUEUE_ACCEPTING_JOBS", "true").strip().lower()
    env_accept = raw_accept not in {"0", "false", "no", "off"}
    raw_reason = os.environ.get("HEXAQUEUE_INTAKE_PAUSE_REASON", "").strip()
    env_defaults = {
        "accepting_jobs": env_accept,
        "reason": None if env_accept else (raw_reason or None),
    }
    resolved_intake = await settings_port.resolve_namespace(
        SettingNamespace.INTAKE, env_defaults
    )
    if resolved_intake.source == SettingSource.PERSISTED and resolved_intake.values:
        accepting = bool(resolved_intake.values.get("accepting_jobs", True))
        reason = resolved_intake.values.get("reason")
        coord.set_intake_state(
            accepting,
            reason=str(reason) if reason is not None else None,
        )


async def _hydrate_notification_settings(di: ContainerPort) -> None:
    """Restore persisted notification routing settings onto NotificationDispatcher on startup."""
    settings_port = (
        di.resolve(ClusterSettingsPort) if ClusterSettingsPort in di else None
    )
    dispatcher = (
        di.resolve(NotificationDispatcher) if NotificationDispatcher in di else None
    )
    if settings_port is None or dispatcher is None:
        return
    env_defaults = NotificationRoutingConfig.from_env().model_dump(mode="json")
    resolved = await settings_port.resolve_namespace(
        SettingNamespace.NOTIFICATIONS, env_defaults
    )
    if resolved.source == SettingSource.PERSISTED and resolved.values:
        dispatcher.update_routing(
            NotificationRoutingConfig.model_validate(resolved.values)
        )
    for record in await settings_port.list_records():
        if record.namespace.startswith("notifications:user:") and record.values:
            prefs = UserNotificationPreferences.model_validate(record.values)
            dispatcher.set_user_preferences(prefs)


async def _hydrate_collateral_gc_settings(
    fastapi_app: FastAPI,
    di: ContainerPort,
) -> CollateralGcConfig:
    """Resolve persisted collateral GC settings via ClusterSettingsPort on startup."""
    server_cfg: ServerConfig | None = getattr(fastapi_app.state, "server_config", None)
    base_cfg = (
        server_cfg.collateral_gc
        if server_cfg is not None
        else CollateralGcConfig.from_env()
    )
    settings_port = (
        di.resolve(ClusterSettingsPort) if ClusterSettingsPort in di else None
    )
    if settings_port is None:
        fastapi_app.state.collateral_gc_config = base_cfg
        return base_cfg
    resolved = await settings_port.resolve_namespace(
        SettingNamespace.COLLATERAL_GC,
        base_cfg.model_dump(mode="json"),
    )
    effective = (
        CollateralGcConfig.model_validate(resolved.values)
        if resolved.source == SettingSource.PERSISTED and resolved.values
        else base_cfg
    )
    fastapi_app.state.collateral_gc_config = effective
    return effective


async def _start_collateral_gc(
    fastapi_app: FastAPI,
    collateral_svc: CollateralServicePort | None,
    gc_cfg: CollateralGcConfig | None = None,
) -> CollateralGcRunner | None:
    """Attach CollateralGcRunner and start its background loop if enabled."""
    if gc_cfg is None:
        server_cfg: ServerConfig | None = getattr(
            fastapi_app.state, "server_config", None
        )
        gc_cfg = getattr(fastapi_app.state, "collateral_gc_config", None) or (
            server_cfg.collateral_gc
            if server_cfg is not None
            else CollateralGcConfig.from_env()
        )
    if collateral_svc is None:
        fastapi_app.state.collateral_gc_runner = None
        return None
    gc_runner = CollateralGcRunner(
        service=collateral_svc,
        interval_seconds=gc_cfg.interval_seconds,
        max_age_seconds=gc_cfg.max_age_seconds,
        high_watermark_bytes=gc_cfg.high_watermark_bytes,
    )
    if gc_cfg.enabled:
        await gc_runner.start()
    fastapi_app.state.collateral_gc_runner = gc_runner
    return gc_runner


async def _hydrate_lease_coordinator(di: ContainerPort) -> None:
    """Restore persisted workers, active leases, and pending tasks on startup."""
    coord = di.resolve(SliceLeaseCoordinator) if SliceLeaseCoordinator in di else None
    hydrate_fn: Any = getattr(coord, "hydrate_from_store", None)
    if callable(hydrate_fn):
        await hydrate_fn()


async def _close_server_resources(
    fastapi_app: FastAPI,
    di: ContainerPort,
    coordinator: Any,
) -> None:
    """Close storage engines and durable loggers during graceful shutdown."""
    scheduler_storage = (
        di.resolve(SchedulerStoragePort) if SchedulerStoragePort in di else None
    )
    if scheduler_storage is not None:
        await scheduler_storage.close()
    settings_port = (
        di.resolve(ClusterSettingsPort) if ClusterSettingsPort in di else None
    )
    for resource in (
        getattr(coordinator, "_lease_store", None),
        settings_port,
        getattr(fastapi_app.state, "audit_logger", None),
    ):
        close_fn: Any = getattr(resource, "close", None)
        if callable(close_fn):
            result = close_fn()
            if inspect.isawaitable(result):
                await result


def _attach_server_lifespan(app: FastAPI, di: ContainerPort) -> None:
    """Attach startup hydration and graceful shutdown storage flush to app."""
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def _server_lifespan(fastapi_app: FastAPI) -> AsyncGenerator[None]:
        async with original_lifespan(fastapi_app):
            ctrl = (
                di.resolve(SchedulerControllerPort)
                if SchedulerControllerPort in di
                else None
            )
            hydrate_fn: Any = getattr(ctrl, "hydrate_from_storage", None)
            if callable(hydrate_fn):
                await hydrate_fn()
            collateral_svc = (
                di.resolve(CollateralServicePort)
                if CollateralServicePort in di
                else None
            )
            col_hydrate_fn: Any = getattr(collateral_svc, "hydrate_from_storage", None)
            if callable(col_hydrate_fn):
                await col_hydrate_fn()
            await _hydrate_lease_coordinator(di)
            await _hydrate_budget_settings(di)
            await _hydrate_intake_settings(di)
            await _hydrate_notification_settings(di)
            gc_cfg = await _hydrate_collateral_gc_settings(fastapi_app, di)
            coordinator = (
                di.resolve(SliceLeaseCoordinator)
                if SliceLeaseCoordinator in di
                else None
            )
            if coordinator is not None and hasattr(coordinator, "start_reconciler"):
                coordinator.start_reconciler()
            gc_runner = await _start_collateral_gc(fastapi_app, collateral_svc, gc_cfg)
            try:
                yield
            finally:
                if gc_runner is not None:
                    await gc_runner.stop()
                if coordinator is not None:
                    shutdown_fn: Any = getattr(coordinator, "shutdown", None)
                    if callable(shutdown_fn):
                        await shutdown_fn()
                    elif hasattr(coordinator, "stop_reconciler"):
                        await coordinator.stop_reconciler()
                await _close_server_resources(fastapi_app, di, coordinator)

    app.router.lifespan_context = _server_lifespan


__all__ = [
    "create_server_api_router",
    "create_server_app",
]
