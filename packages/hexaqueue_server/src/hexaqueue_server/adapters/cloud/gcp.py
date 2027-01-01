"""Google Cloud Platform Managed Instance Group (MIG) adapter.

Notes/Architectural Intent:
    Implements InstancePoolGovernorPort for GCP Compute Engine MIGs.
    Supports Spot and Preemptible VM lifecycle policies and dynamic pool
    resizing.
"""

import json
import logging
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.credentials import GcpCredentialsConfig
from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.pool import (
    InstancePoolState,
    PoolScaleRequest,
    PoolScaleResult,
)
from hexaqueue_core.ports.freetier import FreeTierGovernorPort
from hexaqueue_core.ports.pool import InstancePoolGovernorPort
from hexaqueue_core.utils.imports import optional_dependency

_LOGGER = logging.getLogger(__name__)


def _resolve_google_credentials(
    credentials: GcpCredentialsConfig | None,
) -> tuple[bool, Any]:
    """Resolve explicit Google service account credentials once if configured.

    Returns:
        Tuple ``(ok, sa_creds_or_none)`` where ``ok=False`` signals simulation fallback.
    """
    if credentials is None or not credentials.is_configured:
        return False, None
    sa_json = credentials.service_account_json
    sa_file = credentials.service_account_file
    if sa_json is not None or sa_file:
        sa_mod = optional_dependency("google.oauth2.service_account")
        if sa_mod is None:
            _LOGGER.warning(
                "google-auth service_account module unavailable; "
                "falling back to GCP simulation mode"
            )
            return False, None
        if sa_json is not None:
            info = json.loads(sa_json.get_secret_value())
            return True, sa_mod.Credentials.from_service_account_info(info)
        return True, sa_mod.Credentials.from_service_account_file(sa_file)
    return True, None


def _build_compute_client(
    client_cls: Any,
    credentials: GcpCredentialsConfig | None,
    *,
    resolved_creds: tuple[bool, Any] | None = None,
) -> Any | None:
    """Construct a GCP Compute client from explicit credentials or ADC.

    Args:
        client_cls: Compute Engine client class (e.g. InstanceGroupManagersClient).
        credentials: Optional GCP credentials configuration.
        resolved_creds: Optional pre-resolved ``(ok, sa_creds)`` tuple to share
            across multiple Compute clients without re-reading key files.

    Returns:
        Instantiated Compute client, or None if unavailable or initialization fails.

    Notes/Architectural Intent:
        Honors service_account_json and service_account_file explicitly before
        falling back to Application Default Credentials (ADC) so callers do not
        silently drop into simulation mode when key files are configured without
        GOOGLE_APPLICATION_CREDENTIALS.
    """
    try:
        ok, sa_creds = (
            resolved_creds
            if resolved_creds is not None
            else _resolve_google_credentials(credentials)
        )
        if not ok:
            return None
        if sa_creds is not None:
            return client_cls(credentials=sa_creds)
        return client_cls()
    except Exception as err:
        _LOGGER.warning(
            "Failed to initialize GCP compute client %s: %s; "
            "falling back to simulation mode",
            getattr(client_cls, "__name__", repr(client_cls)),
            err,
        )
        return None


class GcpManagedInstanceGroupAdapter(InstancePoolGovernorPort):
    """Adapter for governing GCP Managed Instance Groups (MIGs)."""

    def __init__(
        self,
        compute_client: Any = None,
        project: str = "default-project",
        zone: str = "us-central1-a",
        instance_templates_client: Any = None,
    ) -> None:
        """Initialize GCP MIG adapter.

        Args:
            compute_client: Injected GCP compute client or mock.
            project: GCP project identifier.
            zone: Default GCP compute zone.
            instance_templates_client: Optional ``InstanceTemplatesClient`` used
                to clone instance templates with ephemeral ``hq-tailscale-auth-key``
                metadata during scale-up.

        Notes/Architectural Intent:
            Hermetically testable through client injection without external Google Cloud dependencies.
        """
        self._client = compute_client
        self._templates_client = instance_templates_client
        self._project = project
        self._zone = zone
        self._local_pools: dict[str, InstancePoolState] = {}

    def register_mock_pool(self, pool: InstancePoolState) -> None:
        """Register a pool in the in-memory store for hermetic testing.

        Args:
            pool: Initial InstancePoolState snapshot.
        """
        self._local_pools[pool.pool_id] = pool

    @classmethod
    def from_credentials(
        cls,
        credentials: GcpCredentialsConfig | None = None,
        project: str | None = None,
        zone: str | None = None,
    ) -> "GcpManagedInstanceGroupAdapter":
        """Factory creating a GCP MIG adapter from GcpCredentialsConfig.

        Args:
            credentials: Optional GCP credentials configuration.
            project: Optional GCP project override.
            zone: Optional GCP zone override.

        Returns:
            Configured GcpManagedInstanceGroupAdapter instance.

        Notes/Architectural Intent:
            Attempts to configure Google Cloud Compute client if google-cloud-compute
            is installed and credentials/WIF are configured; otherwise falls back
            gracefully to hermetic simulation mode.
        """
        client = None
        templates_client = None
        target_project = project or (
            credentials.project_id
            if credentials and credentials.project_id
            else "default-project"
        )
        target_zone = zone or (
            credentials.zone if credentials and credentials.zone else "us-central1-a"
        )

        compute_mod = optional_dependency("google.cloud.compute_v1")
        if compute_mod is not None:
            resolved = _resolve_google_credentials(credentials)
            client = _build_compute_client(
                compute_mod.InstanceGroupManagersClient,
                credentials,
                resolved_creds=resolved,
            )
            if hasattr(compute_mod, "InstanceTemplatesClient"):
                templates_client = _build_compute_client(
                    compute_mod.InstanceTemplatesClient,
                    credentials,
                    resolved_creds=resolved,
                )

        return cls(
            compute_client=client,
            project=target_project,
            zone=target_zone,
            instance_templates_client=templates_client,
        )

    async def get_pool_state(self, pool_id: str) -> InstancePoolState:
        """Query real-time MIG capacity and instance count.

        Args:
            pool_id: Name of the Managed Instance Group.

        Returns:
            InstancePoolState containing current capacity.

        Raises:
            HexaqueueError: If MIG cannot be found.
        """
        if self._client is not None:
            try:
                mig = self._client.get(
                    project=self._project,
                    zone=self._zone,
                    instance_group_manager=pool_id,
                )
                target_size = getattr(mig, "target_size", 0)
                current_size = getattr(mig, "current_actions", {})
                none_count = getattr(current_size, "none", target_size)
                return InstancePoolState(
                    pool_id=pool_id,
                    provider=CspProvider.GCP,
                    min_nodes=0,
                    max_nodes=100,
                    desired_nodes=target_size,
                    current_nodes=target_size,
                    ready_nodes=none_count,
                    spot_nodes=target_size,
                    updated_at=datetime.now(UTC),
                )
            except Exception as err:
                msg = f"Failed to get GCP MIG '{pool_id}': {err}"
                raise HexaqueueError(msg) from err

        if pool_id not in self._local_pools:
            msg = f"GCP MIG '{pool_id}' not found in registered pools"
            raise HexaqueueError(msg)
        return self._local_pools[pool_id]

    async def list_pools(self) -> Sequence[InstancePoolState]:
        """List all managed GCP MIGs.

        Returns:
            Sequence of InstancePoolState descriptors.

        Raises:
            HexaqueueError: If GCP API fails.
        """
        if self._client is not None:
            try:
                migs = self._client.list(project=self._project, zone=self._zone)
                results: list[InstancePoolState] = []
                for mig in migs:
                    name = getattr(mig, "name", "")
                    size = getattr(mig, "target_size", 0)
                    results.append(
                        InstancePoolState(
                            pool_id=name,
                            provider=CspProvider.GCP,
                            min_nodes=0,
                            max_nodes=100,
                            desired_nodes=size,
                            current_nodes=size,
                            ready_nodes=size,
                            updated_at=datetime.now(UTC),
                        )
                    )
                return results
            except Exception as err:
                msg = f"Failed to list GCP MIGs: {err}"
                raise HexaqueueError(msg) from err

        return list(self._local_pools.values())

    def _apply_mesh_auth_key_to_mig(self, pool_id: str, raw_key: str) -> None:
        """Clone the MIG's instance template with ``hq-tailscale-auth-key`` metadata."""
        if not raw_key or any(ch.isspace() for ch in raw_key):
            msg = "mesh_auth_key cannot be empty or contain whitespace"
            raise HexaqueueError(msg)
        if self._templates_client is None:
            msg = (
                "GCP InstanceTemplatesClient is required to inject "
                "mesh_auth_key into MIG metadata"
            )
            raise HexaqueueError(msg)

        mig = self._client.get(
            project=self._project,
            zone=self._zone,
            instance_group_manager=pool_id,
        )
        current_tpl_url = getattr(mig, "instance_template", "")
        if not isinstance(current_tpl_url, str) or not current_tpl_url.strip():
            msg = f"GCP MIG '{pool_id}' has no active instance_template"
            raise HexaqueueError(msg)
        tpl_name = current_tpl_url.rstrip("/").rsplit("/", 1)[-1]
        base_tpl = self._templates_client.get(
            project=self._project,
            instance_template=tpl_name,
        )

        compute_mod = optional_dependency("google.cloud.compute_v1")
        props = getattr(base_tpl, "properties", None)
        meta = getattr(props, "metadata", None)
        items = list(getattr(meta, "items", []) or [])
        filtered = [
            item
            for item in items
            if getattr(item, "key", None) != "hq-tailscale-auth-key"
        ]
        if compute_mod is not None and hasattr(compute_mod, "Items"):
            new_item = compute_mod.Items(key="hq-tailscale-auth-key", value=raw_key)
        else:
            new_item = {"key": "hq-tailscale-auth-key", "value": raw_key}
        filtered.append(new_item)
        if meta is not None:
            meta.items = filtered

        new_name = f"{pool_id}-ts-{int(time.time())}-{uuid4().hex[:6]}"
        if compute_mod is not None and hasattr(compute_mod, "InstanceTemplate"):
            new_tpl = compute_mod.InstanceTemplate(
                name=new_name,
                properties=props,
            )
        else:
            new_tpl = {"name": new_name, "properties": props}

        op = self._templates_client.insert(
            project=self._project,
            instance_template_resource=new_tpl,
        )
        if hasattr(op, "result"):
            op.result()

        tpl_ref = f"projects/{self._project}/global/instanceTemplates/{new_name}"
        if compute_mod is not None and hasattr(
            compute_mod, "InstanceGroupManagersSetInstanceTemplateRequest"
        ):
            set_req = compute_mod.InstanceGroupManagersSetInstanceTemplateRequest(
                instance_template=tpl_ref
            )
        else:
            set_req = {"instance_template": tpl_ref}

        set_op = self._client.set_instance_template(
            project=self._project,
            zone=self._zone,
            instance_group_manager=pool_id,
            instance_group_managers_set_instance_template_request_resource=set_req,
        )
        if hasattr(set_op, "result"):
            set_op.result()

    async def scale_pool(self, request: PoolScaleRequest) -> PoolScaleResult:
        """Resize GCP MIG target size, optionally injecting a single-use mesh key.

        Args:
            request: PoolScaleRequest with target capacity and scaling reason.

        Returns:
            PoolScaleResult indicating resize outcome.

        Raises:
            HexaqueueError: If template update or resize operation fails.
        """
        prev_nodes = 0
        if self._client is not None:
            try:
                current_state = await self.get_pool_state(request.pool_id)
                prev_nodes = current_state.current_nodes
                if request.mesh_auth_key is not None and request.target_nodes > 0:
                    self._apply_mesh_auth_key_to_mig(
                        request.pool_id,
                        request.mesh_auth_key.get_secret_value(),
                    )
                self._client.resize(
                    project=self._project,
                    zone=self._zone,
                    instance_group_manager=request.pool_id,
                    size=request.target_nodes,
                )
                return PoolScaleResult(
                    pool_id=request.pool_id,
                    previous_nodes=prev_nodes,
                    target_nodes=request.target_nodes,
                    success=True,
                    message=f"GCP MIG resized to {request.target_nodes}",
                )
            except HexaqueueError:
                raise
            except Exception as err:
                msg = f"Failed to resize GCP MIG '{request.pool_id}': {err}"
                raise HexaqueueError(msg) from err

        if request.pool_id not in self._local_pools:
            msg = f"GCP MIG '{request.pool_id}' not found"
            raise HexaqueueError(msg)

        prev = self._local_pools[request.pool_id].current_nodes
        updated = self._local_pools[request.pool_id].model_copy(
            update={
                "desired_nodes": request.target_nodes,
                "current_nodes": request.target_nodes,
                "ready_nodes": request.target_nodes,
                "updated_at": datetime.now(UTC),
            }
        )
        self._local_pools[request.pool_id] = updated
        return PoolScaleResult(
            pool_id=request.pool_id,
            previous_nodes=prev,
            target_nodes=request.target_nodes,
            success=True,
            message="GCP MIG resized successfully",
        )


class GcpInstancePoolAdapter(InstancePoolGovernorPort):
    """Subordinate GCP Always-Free e2-micro adapter for x86_64 and OCI spillover.

    Notes/Architectural Intent:
        Manages a subordinate GCP Always-Free e2-micro instance (x86_64, 2 vCPUs
        burstable, 1 GB RAM, 30 GB disk) via Compute Engine InstancesClient or
        hermetic local simulation. Enforces Always-Free single-instance bounds
        and zero inbound public ports (connects outbound to OCI controller :8001).
    """

    ALWAYS_FREE_MACHINE_TYPE = "e2-micro"
    ALWAYS_FREE_MAX_INSTANCES = 1

    def __init__(
        self,
        instances_client: Any = None,
        project: str = "default-project",
        zone: str = "us-central1-a",
        free_tier_governor: FreeTierGovernorPort | None = None,
        machine_type: str = ALWAYS_FREE_MACHINE_TYPE,
    ) -> None:
        """Initialize subordinate GCP e2-micro instance pool adapter.

        Args:
            instances_client: Injected GCP Compute InstancesClient or mock.
            project: GCP project identifier.
            zone: GCP Always-Free eligible compute zone (e.g. 'us-central1-a').
            free_tier_governor: Optional FreeTierGovernorPort for quota enforcement.
            machine_type: Compute Engine machine type (defaults to 'e2-micro').
        """
        self._client = instances_client
        self._project = project
        self._zone = zone
        self._governor = free_tier_governor
        self._machine_type = machine_type
        self._local_pools: dict[str, InstancePoolState] = {}

    def register_mock_pool(self, pool: InstancePoolState) -> None:
        """Register an in-memory GCP e2-micro pool snapshot for hermetic testing.

        Args:
            pool: Initial InstancePoolState snapshot.
        """
        self._local_pools[pool.pool_id] = pool

    @classmethod
    def from_credentials(
        cls,
        credentials: GcpCredentialsConfig | None = None,
        project: str | None = None,
        zone: str | None = None,
        free_tier_governor: FreeTierGovernorPort | None = None,
    ) -> "GcpInstancePoolAdapter":
        """Factory creating a subordinate GCP e2-micro adapter from credentials.

        Args:
            credentials: Optional GCP credentials configuration.
            project: Optional GCP project override.
            zone: Optional GCP zone override.
            free_tier_governor: Optional FreeTierGovernorPort instance.

        Returns:
            Configured GcpInstancePoolAdapter instance.
        """
        client = None
        target_project = project or (
            credentials.project_id
            if credentials and credentials.project_id
            else "default-project"
        )
        target_zone = zone or (
            credentials.zone if credentials and credentials.zone else "us-central1-a"
        )

        compute_mod = optional_dependency("google.cloud.compute_v1")
        if compute_mod is not None:
            client = _build_compute_client(
                compute_mod.InstancesClient,
                credentials,
            )

        return cls(
            instances_client=client,
            project=target_project,
            zone=target_zone,
            free_tier_governor=free_tier_governor,
        )

    async def get_pool_state(self, pool_id: str) -> InstancePoolState:
        """Query real-time status of the subordinate GCP e2-micro instance.

        Args:
            pool_id: GCP Compute Engine instance name.

        Returns:
            InstancePoolState representing running (1) or terminated (0) capacity.

        Raises:
            HexaqueueError: If instance lookup fails.
        """
        if self._client is not None:
            try:
                inst = self._client.get(
                    project=self._project,
                    zone=self._zone,
                    instance=pool_id,
                )
                status = str(getattr(inst, "status", "TERMINATED")).upper()
                running = 1 if status == "RUNNING" else 0
                return InstancePoolState(
                    pool_id=pool_id,
                    provider=CspProvider.GCP,
                    min_nodes=0,
                    max_nodes=self.ALWAYS_FREE_MAX_INSTANCES,
                    desired_nodes=running,
                    current_nodes=running,
                    ready_nodes=running,
                    spot_nodes=0,
                    updated_at=datetime.now(UTC),
                )
            except Exception as err:
                msg = f"Failed to get GCP e2-micro instance '{pool_id}': {err}"
                raise HexaqueueError(msg) from err

        if pool_id not in self._local_pools:
            msg = f"GCP e2-micro pool '{pool_id}' not found in registered pools"
            raise HexaqueueError(msg)
        return self._local_pools[pool_id]

    async def list_pools(self) -> Sequence[InstancePoolState]:
        """List all subordinate GCP e2-micro pools/instances.

        Returns:
            Sequence of InstancePoolState descriptors.

        Raises:
            HexaqueueError: If GCP API fails.
        """
        if self._client is not None:
            try:
                instances = self._client.list(project=self._project, zone=self._zone)
                results: list[InstancePoolState] = []
                for inst in instances:
                    name = str(getattr(inst, "name", ""))
                    status = str(getattr(inst, "status", "TERMINATED")).upper()
                    running = 1 if status == "RUNNING" else 0
                    results.append(
                        InstancePoolState(
                            pool_id=name,
                            provider=CspProvider.GCP,
                            min_nodes=0,
                            max_nodes=self.ALWAYS_FREE_MAX_INSTANCES,
                            desired_nodes=running,
                            current_nodes=running,
                            ready_nodes=running,
                            updated_at=datetime.now(UTC),
                        )
                    )
                return results
            except Exception as err:
                msg = f"Failed to list GCP e2-micro instances: {err}"
                raise HexaqueueError(msg) from err

        return list(self._local_pools.values())

    async def scale_pool(self, request: PoolScaleRequest) -> PoolScaleResult:
        """Start (1) or stop (0) the subordinate GCP e2-micro instance.

        Args:
            request: PoolScaleRequest with target capacity (clamped to [0, 1]).

        Returns:
            PoolScaleResult indicating start/stop outcome.

        Raises:
            HexaqueueError: If target exceeds Always-Free bounds or API fails.
        """
        if request.target_nodes > self.ALWAYS_FREE_MAX_INSTANCES:
            msg = (
                f"GCP Always-Free e2-micro pool '{request.pool_id}' cannot scale to "
                f"{request.target_nodes} nodes (max {self.ALWAYS_FREE_MAX_INSTANCES})"
            )
            raise HexaqueueError(msg)

        clamped_target = max(
            0, min(self.ALWAYS_FREE_MAX_INSTANCES, request.target_nodes)
        )
        if self._client is not None:
            try:
                current_state = await self.get_pool_state(request.pool_id)
                prev_nodes = current_state.current_nodes
                if clamped_target > 0 and prev_nodes == 0:
                    self._client.start(
                        project=self._project,
                        zone=self._zone,
                        instance=request.pool_id,
                    )
                elif clamped_target == 0 and prev_nodes > 0:
                    self._client.stop(
                        project=self._project,
                        zone=self._zone,
                        instance=request.pool_id,
                    )
                return PoolScaleResult(
                    pool_id=request.pool_id,
                    previous_nodes=prev_nodes,
                    target_nodes=clamped_target,
                    success=True,
                    message=f"GCP e2-micro instance scaled to {clamped_target}",
                )
            except Exception as err:
                msg = (
                    f"Failed to scale GCP e2-micro instance '{request.pool_id}': {err}"
                )
                raise HexaqueueError(msg) from err

        if request.pool_id not in self._local_pools:
            msg = f"GCP e2-micro pool '{request.pool_id}' not found"
            raise HexaqueueError(msg)

        prev = self._local_pools[request.pool_id].current_nodes
        updated = self._local_pools[request.pool_id].model_copy(
            update={
                "desired_nodes": clamped_target,
                "current_nodes": clamped_target,
                "ready_nodes": clamped_target,
                "updated_at": datetime.now(UTC),
            }
        )
        self._local_pools[request.pool_id] = updated
        return PoolScaleResult(
            pool_id=request.pool_id,
            previous_nodes=prev,
            target_nodes=clamped_target,
            success=True,
            message=f"GCP e2-micro scaled to {clamped_target} ({request.reason})",
        )


__all__ = [
    "GcpInstancePoolAdapter",
    "GcpManagedInstanceGroupAdapter",
]
