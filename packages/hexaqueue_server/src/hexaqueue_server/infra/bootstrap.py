"""Bootstrap lifecycle handler and dependency injection composition root for hexaqueue-server.

Notes/Architectural Intent:
    Serves as the centralized Composition Root for Hexaqueue Server, wiring
    domain ports, cloud storage and instance pool governors, the CQRS execution
    pipeline, and the SliceLeaseCoordinator into the Hexastack ContainerPort DI container.
"""

import os
from collections.abc import Sequence

from hexastack_core.infra.container import create_container
from hexastack_core.ports.container import ContainerPort
from hexastack_core.ports.logging import LoggingPort
from hexastack_core.ports.notification import NotificationPort
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_events.adapters.notifications.apprise import AppriseNotificationAdapter
from hexastack_logging.adapters.logger import StructuredLogger

from hexaqueue_collateral.adapters.local import LocalCollateralServiceAdapter
from hexaqueue_collateral.ports.service import CollateralServicePort
from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.adapters.settings import (
    InMemoryClusterSettingsAdapter,
    JsonFileClusterSettingsAdapter,
)
from hexaqueue_core.adapters.storage.oci import OciPresignedStorageAdapter
from hexaqueue_core.adapters.storage.presigned import InMemoryPresignedStorageAdapter
from hexaqueue_core.domain.credentials import (
    FederatedCspCredentialsConfig,
    OciCredentialsConfig,
)
from hexaqueue_core.domain.notification import NotificationRoutingConfig
from hexaqueue_core.infra.bootstrap import HexaqueueBootstrapContext
from hexaqueue_core.infra.notification import NotificationDispatcher
from hexaqueue_core.infra.registries import HexaqueueConfigRegistry
from hexaqueue_core.ports.bootstrap import BootstrapperPort
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_core.ports.mesh import MeshAuthKeyPort
from hexaqueue_core.ports.pool import InstancePoolGovernorPort
from hexaqueue_core.ports.secrets import SecretStorePort
from hexaqueue_core.ports.settings import ClusterSettingsPort
from hexaqueue_core.ports.storage import PresignedStoragePort
from hexaqueue_monitor.adapters.ledger import InMemoryBudgetLedgerAdapter
from hexaqueue_monitor.adapters.local import LocalClusterMonitorAdapter
from hexaqueue_server.adapters.callbacks.github import GitHubRestCallbackAdapter
from hexaqueue_server.adapters.callbacks.outbox import SqliteCallbackOutboxAdapter
from hexaqueue_server.adapters.cloud.gcp import GcpManagedInstanceGroupAdapter
from hexaqueue_server.adapters.cloud.oci import OciInstancePoolAdapter
from hexaqueue_server.adapters.local import (
    LocalSchedulerControllerAdapter,
)
from hexaqueue_server.adapters.mesh.tailscale import TailscaleOAuthKeyAdapter
from hexaqueue_server.adapters.secrets.oci_vault import OciVaultSecretStoreAdapter
from hexaqueue_server.adapters.storage.in_memory import InMemorySchedulerStorageAdapter
from hexaqueue_server.adapters.storage.lease_store import (
    DatabaseLeaseCoordinatorStoreAdapter,
)
from hexaqueue_server.adapters.storage.oracle import OciAutonomousDatabaseStorageAdapter
from hexaqueue_server.adapters.storage.settings import DatabaseClusterSettingsAdapter
from hexaqueue_server.domain.autoscaler import BudgetAwareInstancePoolAutoscaler
from hexaqueue_server.domain.config import ServerConfig
from hexaqueue_server.domain.lease_coordinator import SliceLeaseCoordinator
from hexaqueue_server.infra.callbacks import GitHubCallbackDispatcher
from hexaqueue_server.infra.cqrs.pipeline import (
    create_hexaqueue_execution_pipeline,
)
from hexaqueue_server.infra.security import build_default_security_port
from hexaqueue_server.ports.callbacks import CallbackOutboxPort, GitHubCallbackPort
from hexaqueue_server.ports.controller import SchedulerControllerPort
from hexaqueue_server.ports.lease_store import LeaseCoordinatorStorePort
from hexaqueue_server.ports.storage import SchedulerStoragePort


def _resolve_storage_port(
    di: ContainerPort, provider: str, pool_id: str | None
) -> PresignedStoragePort:
    """Resolve or construct PresignedStoragePort implementation."""
    storage_port = (
        di.resolve(PresignedStoragePort) if PresignedStoragePort in di else None
    )
    if storage_port is not None:
        return storage_port

    if provider == "OCI" or pool_id:
        creds = OciCredentialsConfig(use_instance_principals=True)
        bucket = os.environ.get("HEXAQUEUE_COLLATERAL_BUCKET") or "hexaqueue-collateral"
        namespace = (os.environ.get("HEXAQUEUE_OCI_NAMESPACE") or "").strip() or None
        region = (
            os.environ.get("HEXAQUEUE_OCI_REGION") or os.environ.get("OCI_REGION") or ""
        ).strip() or None
        storage_port = OciPresignedStorageAdapter.from_credentials(
            credentials=creds,
            namespace=namespace,
            bucket_name=bucket,
            region=region,
        )
    else:
        storage_port = InMemoryPresignedStorageAdapter()
    di.add_instance(storage_port, declared_class=PresignedStoragePort)
    return storage_port


def _parse_pool_ids(
    raw_pool_ids: str | None = None,
    fallback_pool_id: str | None = None,
) -> list[str]:
    """Parse and deduplicate ordered cloud instance pool OCIDs from environment strings."""
    source = (
        raw_pool_ids if (raw_pool_ids and raw_pool_ids.strip()) else fallback_pool_id
    )
    if not source:
        return []
    ordered: list[str] = []
    seen: set[str] = set()
    for token in source.split(","):
        cleaned = token.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            ordered.append(cleaned)
    return ordered


def _resolve_mesh_key_minter(
    di: ContainerPort,
    provider: str,
) -> MeshAuthKeyPort | None:
    """Resolve optional Tailscale OAuth key minter backed by OCI Vault."""
    existing = di.resolve(MeshAuthKeyPort) if MeshAuthKeyPort in di else None
    if existing is not None:
        return existing

    secret_ocid = (
        os.environ.get("HEXAQUEUE_TAILSCALE_OAUTH_SECRET_OCID") or ""
    ).strip()
    client_id = (os.environ.get("HEXAQUEUE_TAILSCALE_OAUTH_CLIENT_ID") or "").strip()
    client_id_ocid = (
        os.environ.get("HEXAQUEUE_TAILSCALE_OAUTH_CLIENT_ID_OCID") or ""
    ).strip()
    if not secret_ocid or (not client_id and not client_id_ocid):
        return None

    secret_store = di.resolve(SecretStorePort) if SecretStorePort in di else None
    if secret_store is None:
        if provider != "OCI" and not os.environ.get("HEXAQUEUE_OCI_REGION"):
            return None
        creds = OciCredentialsConfig(use_instance_principals=True)
        secret_store = OciVaultSecretStoreAdapter.from_credentials(credentials=creds)
        di.add_instance(secret_store, declared_class=SecretStorePort)

    tailnet = (os.environ.get("HEXAQUEUE_TAILSCALE_TAILNET") or "-").strip() or "-"
    minter = TailscaleOAuthKeyAdapter(
        secret_store=secret_store,
        client_id=client_id or None,
        client_id_secret_ref=client_id_ocid or None,
        client_secret_ref=secret_ocid,
        tailnet=tailnet,
    )
    di.add_instance(minter, declared_class=MeshAuthKeyPort)
    return minter


def _build_pool_governors(
    provider: str,
    oci_pool_ids: Sequence[str],
    gcp_pool_id: str | None,
) -> dict[str, InstancePoolGovernorPort]:
    """Build per-pool cloud governors with optional GCP spillover fallback."""
    governors: dict[str, InstancePoolGovernorPort] = {}
    if oci_pool_ids and provider == "OCI":
        oci_creds = OciCredentialsConfig(use_instance_principals=True)
        oci_gov = OciInstancePoolAdapter.from_credentials(credentials=oci_creds)
        for pid in oci_pool_ids:
            governors[pid] = oci_gov
    if gcp_pool_id:
        gcp_creds = FederatedCspCredentialsConfig.from_env().gcp
        governors[gcp_pool_id] = GcpManagedInstanceGroupAdapter.from_credentials(
            credentials=gcp_creds,
        )
    return governors


def _resolve_coordinator(
    di: ContainerPort,
    storage_port: PresignedStoragePort,
    collateral_service: CollateralServicePort,
    provider: str,
    pool_id: str | None,
    pool_ids: Sequence[str] | None = None,
    lease_store: LeaseCoordinatorStorePort | None = None,
    gcp_pool_id: str | None = None,
) -> SliceLeaseCoordinator:
    """Resolve or construct SliceLeaseCoordinator implementation."""
    coordinator = (
        di.resolve(SliceLeaseCoordinator) if SliceLeaseCoordinator in di else None
    )
    if coordinator is not None:
        return coordinator

    oci_pool_ids = list(
        pool_ids if pool_ids is not None else ([pool_id] if pool_id else [])
    )
    resolved_pool_ids = list(oci_pool_ids)
    if gcp_pool_id and gcp_pool_id not in resolved_pool_ids:
        resolved_pool_ids.append(gcp_pool_id)
    primary_pool_id = resolved_pool_ids[0] if resolved_pool_ids else None

    autoscaler = (
        di.resolve(BudgetAwareInstancePoolAutoscaler)
        if BudgetAwareInstancePoolAutoscaler in di
        else None
    )
    if autoscaler is None:
        governors = _build_pool_governors(provider, oci_pool_ids, gcp_pool_id)
        if governors:
            mesh_key_minter = _resolve_mesh_key_minter(di, provider)
            autoscaler = BudgetAwareInstancePoolAutoscaler(
                governors=governors,
                mesh_key_minter=mesh_key_minter,
            )
            di.add_instance(
                autoscaler, declared_class=BudgetAwareInstancePoolAutoscaler
            )

    logger = (
        di.resolve(LoggingPort)
        if LoggingPort in di
        else StructuredLogger(name="hexaqueue.server")
    )
    log_store: dict[str, list[LogChunk]] = {}
    coordinator = SliceLeaseCoordinator(
        storage_port=storage_port,
        collateral_service=collateral_service,
        autoscaler=autoscaler,
        pool_id=primary_pool_id,
        pool_ids=resolved_pool_ids,
        logger=logger,
        log_store=log_store,
        lease_store=lease_store,
    )
    di.add_instance(coordinator, declared_class=SliceLeaseCoordinator)
    return coordinator


def _resolve_scheduler_storage(di: ContainerPort) -> SchedulerStoragePort:
    """Resolve or construct SchedulerStoragePort implementation."""
    storage = di.resolve(SchedulerStoragePort) if SchedulerStoragePort in di else None
    if storage is not None:
        return storage

    if OciAutonomousDatabaseStorageAdapter.is_adb_configured():
        storage = OciAutonomousDatabaseStorageAdapter.from_env()
    else:
        storage = InMemorySchedulerStorageAdapter()
    di.add_instance(storage, declared_class=SchedulerStoragePort)
    return storage


def _resolve_cluster_settings(di: ContainerPort) -> ClusterSettingsPort:
    """Resolve or construct ClusterSettingsPort implementation."""
    settings_port = (
        di.resolve(ClusterSettingsPort) if ClusterSettingsPort in di else None
    )
    if settings_port is not None:
        return settings_port

    if OciAutonomousDatabaseStorageAdapter.is_adb_configured():
        settings_port = DatabaseClusterSettingsAdapter.from_env()
    elif os.environ.get("HEXAQUEUE_SETTINGS_FILE"):
        settings_port = JsonFileClusterSettingsAdapter()
    else:
        settings_port = InMemoryClusterSettingsAdapter()
    di.add_instance(settings_port, declared_class=ClusterSettingsPort)
    return settings_port


def _resolve_notification_dispatcher(di: ContainerPort) -> NotificationDispatcher:
    """Resolve or construct NotificationPort + NotificationDispatcher from env/DI."""
    dispatcher = (
        di.resolve(NotificationDispatcher) if NotificationDispatcher in di else None
    )
    if dispatcher is not None:
        return dispatcher

    port = di.resolve(NotificationPort) if NotificationPort in di else None
    if port is None:
        try:
            port = AppriseNotificationAdapter()
            di.add_instance(port, declared_class=NotificationPort)
        except Exception:  # noqa: BLE001
            port = None

    logger = di.resolve(LoggingPort) if LoggingPort in di else None
    routing = NotificationRoutingConfig.from_env()
    dispatcher = NotificationDispatcher(
        notification_port=port,
        routing=routing,
        logger=logger,
    )
    dispatcher.update_routing(routing)
    di.add_instance(dispatcher, declared_class=NotificationDispatcher)
    return dispatcher


def _resolve_pipeline(
    di: ContainerPort,
    coordinator: SliceLeaseCoordinator,
    storage_port: PresignedStoragePort,
    collateral_service: CollateralServicePort,
    scheduler_storage: SchedulerStoragePort,
) -> ExecutionPipeline:
    """Resolve or construct ExecutionPipeline and wire coordinator controller."""
    pipeline = di.resolve(ExecutionPipeline) if ExecutionPipeline in di else None
    if pipeline is not None:
        if coordinator.controller is None:
            ctrl = getattr(pipeline, "controller", None) or getattr(
                getattr(pipeline, "service", None), "controller", None
            )
            if ctrl is not None:
                coordinator.set_controller(ctrl)
                if hasattr(ctrl, "set_lease_coordinator"):
                    ctrl.set_lease_coordinator(coordinator)
        return pipeline

    queue = InMemoryJobQueueAdapter()
    budget_port = InMemoryBudgetLedgerAdapter()
    cluster_monitor = LocalClusterMonitorAdapter()
    dispatcher = _resolve_notification_dispatcher(di)
    coordinator.set_alert_callback(dispatcher.dispatch_ops_alert)
    if BudgetAwareInstancePoolAutoscaler in di:
        autoscaler = di.resolve(BudgetAwareInstancePoolAutoscaler)
        autoscaler.set_alert_callback(dispatcher.dispatch_ops_alert)
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        budget_port=budget_port,
        cluster_monitor=cluster_monitor,
        lease_coordinator=coordinator,
        storage=scheduler_storage,
        notification_dispatcher=dispatcher,
    )
    di.add_instance(controller, declared_class=SchedulerControllerPort)
    coordinator.set_controller(controller)

    log_store = getattr(coordinator, "_log_store", None)
    pipeline = create_hexaqueue_execution_pipeline(
        controller=controller,
        log_store=log_store,
        budget_port=budget_port,
        cluster_monitor=cluster_monitor,
        storage_port=storage_port,
        collateral_service=collateral_service,
    )
    di.add_instance(pipeline, declared_class=ExecutionPipeline)
    return pipeline


def bootstrap_server_container(
    config: ServerConfig | None = None,
    container: ContainerPort | None = None,
) -> ContainerPort:
    """Bootstrap and register all server domain services and ports into the DI container.

    Args:
        config: Optional ServerConfig instance.
        container: Optional pre-existing ContainerPort container.

    Returns:
        Populated ContainerPort instance with registered services.

    Notes/Architectural Intent:
        Acts as the authoritative Composition Root for the Hexaqueue Server. Resolves
        cloud infrastructure adapters (OCI Object Storage, A1 Instance Pool autoscalers)
        when CSP is configured, or cleanly provides in-memory hermetic equivalents.
    """
    server_cfg = config or ServerConfig()
    di = container or create_container()

    provider = os.environ.get("HEXAQUEUE_CSP_PROVIDER", "LOCAL").upper()
    raw_pool_ids = os.environ.get("HEXAQUEUE_OCI_INSTANCE_POOL_IDS")
    fallback_pool_id = os.environ.get(
        "HEXAQUEUE_OCI_INSTANCE_POOL_ID"
    ) or os.environ.get("HEXAQUEUE_INSTANCE_POOL_ID")
    resolved_pool_ids = _parse_pool_ids(raw_pool_ids, fallback_pool_id)
    pool_id = resolved_pool_ids[0] if resolved_pool_ids else None
    gcp_pool_id = (
        os.environ.get("HEXAQUEUE_GCP_MIG_NAME")
        or os.environ.get("HEXAQUEUE_GCP_POOL_ID")
        or ""
    ).strip() or None

    storage_port = _resolve_storage_port(di, provider, pool_id)
    scheduler_storage = _resolve_scheduler_storage(di)
    _resolve_cluster_settings(di)

    collateral_service = (
        di.resolve(CollateralServicePort) if CollateralServicePort in di else None
    )
    if collateral_service is None:
        collateral_service = LocalCollateralServiceAdapter(
            security_port=build_default_security_port(),
            storage_port=storage_port,
            metadata_store=scheduler_storage,
        )
        di.add_instance(collateral_service, declared_class=CollateralServicePort)

    coordinator = _resolve_coordinator(
        di,
        storage_port,
        collateral_service,
        provider,
        pool_id,
        pool_ids=resolved_pool_ids,
        gcp_pool_id=gcp_pool_id,
        lease_store=(
            di.resolve(LeaseCoordinatorStorePort)
            if LeaseCoordinatorStorePort in di
            else (
                DatabaseLeaseCoordinatorStoreAdapter(engine=scheduler_storage._engine)
                if isinstance(scheduler_storage, OciAutonomousDatabaseStorageAdapter)
                else None
            )
        ),
    )
    _resolve_pipeline(
        di, coordinator, storage_port, collateral_service, scheduler_storage
    )
    _resolve_github_callbacks(di)

    if ServerConfig not in di:
        di.add_instance(server_cfg, declared_class=ServerConfig)

    return di


def _resolve_github_callbacks(di: ContainerPort) -> GitHubCallbackDispatcher:
    """Resolve or construct durable GitHubCallbackDispatcher and attach controller hook."""
    if CallbackOutboxPort not in di:
        db_path = os.environ.get("HEXAQUEUE_CALLBACK_DB_PATH", ":memory:")
        di.add_instance(
            SqliteCallbackOutboxAdapter(db_path),
            declared_class=CallbackOutboxPort,
        )
    if GitHubCallbackPort not in di:
        di.add_instance(
            GitHubRestCallbackAdapter(),
            declared_class=GitHubCallbackPort,
        )
    dispatcher = (
        di.resolve(GitHubCallbackDispatcher)
        if GitHubCallbackDispatcher in di
        else GitHubCallbackDispatcher(
            di.resolve(CallbackOutboxPort),
            di.resolve(GitHubCallbackPort),
        )
    )
    if GitHubCallbackDispatcher not in di:
        di.add_instance(dispatcher, declared_class=GitHubCallbackDispatcher)
    if SchedulerControllerPort in di:
        controller = di.resolve(SchedulerControllerPort)
        if isinstance(controller, LocalSchedulerControllerAdapter):
            controller.set_run_terminal_hook(
                lambda run_id, outcome: dispatcher.on_run_completed(run_id, outcome)
            )
            controller.set_run_retried_hook(
                lambda run_id: dispatcher.on_run_retried(run_id)
            )
    return dispatcher


class ServerBootstrapper(BootstrapperPort):
    """Bootstrapper for hexaqueue-server services and registries."""

    name: str = "server"
    order: int = 30

    def register_config(self, registry: HexaqueueConfigRegistry) -> None:
        """Register server configuration models."""
        registry.register(ServerConfig)

    def configure(self, context: HexaqueueBootstrapContext) -> None:
        """Configure server services in application DI container."""
        cfg: ServerConfig | None = None
        if ServerConfig in context.container:
            try:
                cfg = context.container.resolve(ServerConfig)
            except Exception:
                cfg = None
        bootstrap_server_container(config=cfg, container=context.container)


__all__ = [
    "bootstrap_server_container",
    "ServerBootstrapper",
]
