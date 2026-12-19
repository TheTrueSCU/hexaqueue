"""HTTP remote controller adapter for distributed Hexaqueue clients.

Notes/Architectural Intent:
    Implements SchedulerControllerPort over HTTP against a separately running
    hexaqueue-server controller process so standalone dashboard and CLI deployments
    never disrupt active pipeline runs or compute worker leases.
"""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from hexaqueue_core.domain.collateral import CollateralGcSettingsStatus
from hexaqueue_core.domain.cqrs import (
    DeadLetterQueueReport,
    NodesReport,
)
from hexaqueue_core.domain.infra_logs import InfraLogQueryResult, InfraLogSource
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.node import ComputeNodeProfile
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationRoutingConfig,
    UserNotificationPreferences,
)
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_core.domain.retry import DeadLetterRecord
from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
from hexaqueue_server.domain.memento import (
    DagRewindReport,
    PlacementSimulationReport,
    SchedulerMemento,
)
from hexaqueue_server.domain.placement import PlacementDecision
from hexaqueue_worker.domain.pty import PtySessionInfo, PtySessionRequest


class _HttpClusterOpsMixin:
    """Cluster node, placement, notification, and GC HTTP client methods."""

    if TYPE_CHECKING:

        async def _request(
            self,
            method: str,
            path: str,
            *,
            json_body: dict[str, Any] | None = None,
        ) -> Any:
            raise NotImplementedError

    async def register_node(self, profile: ComputeNodeProfile) -> None:
        """Register a compute worker node with the remote controller.

        Args:
            profile: Initial compute node profile and resource capacity.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        await self._request(
            "POST",
            "/v1/nodes/register",
            json_body={"profile": profile.model_dump(mode="json")},
        )

    async def heartbeat_node(
        self,
        worker_id: str,
        active_job_ids: list[str] | None = None,
        cached_collateral_hashes: list[str] | None = None,
        pulse: NodeTelemetryPulse | None = None,
    ) -> ComputeNodeProfile:
        """Record a heartbeat pulse from a compute worker node.

        Args:
            worker_id: Unique worker node identifier.
            active_job_ids: Optional list of in-flight job IDs on the worker.
            cached_collateral_hashes: Optional list of CAS hashes cached on the node.
            pulse: Optional telemetry pulse emitted by the worker node.

        Returns:
            Updated ComputeNodeProfile instance.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        payload: dict[str, Any] = {
            "worker_id": worker_id,
            "active_job_ids": active_job_ids or [],
            "cached_collateral_hashes": cached_collateral_hashes or [],
        }
        if pulse is not None:
            payload["pulse"] = pulse.model_dump(mode="json")
        data = await self._request("POST", "/v1/nodes/heartbeat", json_body=payload)
        return ComputeNodeProfile.model_validate(data)

    async def list_nodes(self) -> list[ComputeNodeProfile]:
        """Retrieve all registered compute worker nodes from the remote controller.

        Returns:
            List of ComputeNodeProfile instances.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        data = await self._request("GET", "/v1/nodes/profiles")
        return NodesReport.model_validate(data).nodes

    async def list_node_pulses(self) -> list[NodeTelemetryPulse]:
        """Retrieve live worker NodeTelemetryPulse records from the remote controller.

        Returns:
            List of live ``NodeTelemetryPulse`` records from ``GET /v1/nodes``.

        Raises:
            HexaqueueError: If the controller request fails.

        Notes/Architectural Intent:
            Fetches live CPU, RAM, scratch, and active-job telemetry directly from
            the controller's ``/v1/nodes`` endpoint instead of reconstructing
            synthetic zeros from static ``ComputeNodeProfile`` records.
        """
        data = await self._request("GET", "/v1/nodes")
        if not isinstance(data, list):
            return []
        return [NodeTelemetryPulse.model_validate(item) for item in data]

    async def get_cluster_scaling(self) -> ClusterScalingSnapshot:
        """Retrieve cached burst-pool scaling and autoscaler snapshot from remote controller.

        Returns:
            ``ClusterScalingSnapshot`` from ``GET /v1/cluster/scaling``.
        """
        data = await self._request("GET", "/v1/cluster/scaling")
        return ClusterScalingSnapshot.model_validate(data)

    async def reconcile_capacity(self) -> ClusterScalingSnapshot:
        """Trigger immediate burst-pool capacity reconciliation on remote controller.

        Returns:
            Updated ``ClusterScalingSnapshot`` from ``POST /v1/cluster/scaling/reconcile``.
        """
        data = await self._request("POST", "/v1/cluster/scaling/reconcile")
        return ClusterScalingSnapshot.model_validate(data)

    async def create_pty_session(
        self,
        request: PtySessionRequest,
    ) -> PtySessionInfo:
        """Allocate an interactive PTY session for a running job on the remote controller.

        Args:
            request: PtySessionRequest payload describing terminal dimensions and command.

        Returns:
            Allocated PtySessionInfo.

        Raises:
            HexaqueueError: If the controller rejects or fails session creation.
        """
        payload = {
            "job_id": request.job_id,
            "session_id": request.session_id,
            "command": request.command,
            "user_id": request.user_id,
            "rows": request.rows,
            "cols": request.cols,
            "term_type": request.term_type,
        }
        data = await self._request(
            "POST", f"/v1/jobs/{request.job_id}/pty", json_body=payload
        )
        return PtySessionInfo.model_validate(data)

    async def create_bastion_session(self, node_id: str) -> PtySessionInfo:
        """Allocate an administrative bastion shell session on a compute worker node.

        Args:
            node_id: Target compute worker node identifier.

        Returns:
            Allocated PtySessionInfo for node shell attach.

        Raises:
            HexaqueueError: If the controller denies elevation or fails session allocation.
        """
        data = await self._request("POST", f"/v1/nodes/{node_id}/ssh")
        return PtySessionInfo.model_validate(data)

    async def evaluate_node_failures(
        self,
        timeout_unhealthy_seconds: float = 15.0,
        timeout_dead_seconds: float = 30.0,
    ) -> list[ComputeNodeProfile]:
        """Reject internal failure evaluation on remote controller clients.

        Args:
            timeout_unhealthy_seconds: Unused on remote clients.
            timeout_dead_seconds: Unused on remote clients.

        Raises:
            NotImplementedError: Always raised because failure evaluation is controller-internal.
        """
        raise NotImplementedError(
            "evaluate_node_failures is controller-internal and not exposed over HTTP",
        )

    async def list_dead_letters(self, limit: int = 50) -> list[DeadLetterRecord]:
        """Retrieve preserved dead-lettered job failure records from the remote controller.

        Args:
            limit: Maximum count of dead-letter records to return.

        Returns:
            List of DeadLetterRecord entries.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        data = await self._request("GET", "/v1/dlq")
        return DeadLetterQueueReport.model_validate(data).records[:limit]

    async def schedule_placement(
        self,
        job_id: str,
        collateral_hash_map: dict[str, str] | None = None,
    ) -> PlacementDecision:
        """Reject internal placement scheduling on remote controller clients.

        Args:
            job_id: Unused on remote clients.
            collateral_hash_map: Unused on remote clients.

        Raises:
            NotImplementedError: Always raised because scheduling is controller-internal.
        """
        raise NotImplementedError(
            "schedule_placement is controller-internal and not exposed over HTTP",
        )

    def create_memento(self) -> SchedulerMemento:
        """Reject internal memento capture on remote controller clients.

        Raises:
            NotImplementedError: Always raised because mementos are controller-internal.
        """
        raise NotImplementedError(
            "create_memento is controller-internal and not exposed over HTTP",
        )

    def restore_memento(self, memento: SchedulerMemento) -> None:
        """Reject internal memento restoration on remote controller clients.

        Args:
            memento: Unused on remote clients.

        Raises:
            NotImplementedError: Always raised because mementos are controller-internal.
        """
        raise NotImplementedError(
            "restore_memento is controller-internal and not exposed over HTTP",
        )

    async def simulate_placement(
        self,
        candidate_jobs: Sequence[JobSpec],
        collateral_hash_map: dict[str, str] | None = None,
    ) -> PlacementSimulationReport:
        """Simulate speculative placement on the remote controller.

        Args:
            candidate_jobs: List of JobSpec instances to simulate.
            collateral_hash_map: Optional collateral hash mapping.

        Returns:
            PlacementSimulationReport containing hypothetical placement outcomes.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        data = await self._request(
            "POST",
            "/v1/scheduler/simulate-placement",
            json_body={
                "candidate_jobs": [
                    job.model_dump(mode="json") for job in candidate_jobs
                ],
                "collateral_hash_map": collateral_hash_map,
            },
        )
        return PlacementSimulationReport.model_validate(data)

    async def rewind_run(
        self,
        run_id: str,
        target_job_ids: Sequence[str],
    ) -> DagRewindReport:
        """Rewind specified jobs and downstream dependents on the remote controller.

        Args:
            run_id: Pipeline run identifier.
            target_job_ids: Seed job IDs to reset and restart.

        Returns:
            DagRewindReport summarizing reset, re-enqueued, and unaffected tasks.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        data = await self._request(
            "POST",
            f"/v1/runs/{run_id}/rewind",
            json_body={"target_job_ids": list(target_job_ids)},
        )
        return DagRewindReport.model_validate(data)

    async def get_notification_settings(self) -> NotificationRoutingConfig:
        """Fetch active category-routed Apprise notification settings from remote controller.

        Returns:
            Masked ``NotificationRoutingConfig`` from ``GET /v1/cluster/notifications/settings``.

        Raises:
            HexaqueueError: If the controller request fails or denies access.
        """
        data = await self._request("GET", "/v1/cluster/notifications/settings")
        return NotificationRoutingConfig.model_validate(data)

    async def update_notification_settings(
        self,
        config: NotificationRoutingConfig,
    ) -> NotificationRoutingConfig:
        """Persist updated Apprise notification settings on the remote controller.

        Args:
            config: Updated category-routed notification configuration.

        Returns:
            Persisted and masked ``NotificationRoutingConfig`` from ``PUT /v1/cluster/notifications/settings``.

        Raises:
            HexaqueueError: If the controller request fails or denies access.
        """
        data = await self._request(
            "PUT",
            "/v1/cluster/notifications/settings",
            json_body=config.model_dump(mode="json"),
        )
        return NotificationRoutingConfig.model_validate(data)

    async def get_user_notification_preferences(self) -> UserNotificationPreferences:
        """Fetch caller's personal notification preferences from remote controller.

        Returns:
            Masked ``UserNotificationPreferences`` from ``GET /v1/cluster/notifications/preferences``.

        Raises:
            HexaqueueError: If the controller request fails or denies access.
        """
        data = await self._request("GET", "/v1/cluster/notifications/preferences")
        return UserNotificationPreferences.model_validate(data)

    async def update_user_notification_preferences(
        self,
        prefs: UserNotificationPreferences,
    ) -> UserNotificationPreferences:
        """Persist updated personal notification preferences on the remote controller.

        Args:
            prefs: Updated personal notification filter preferences.

        Returns:
            Persisted and masked ``UserNotificationPreferences``.

        Raises:
            HexaqueueError: If the controller request fails or denies access.
        """
        data = await self._request(
            "PUT",
            "/v1/cluster/notifications/preferences",
            json_body=prefs.model_dump(mode="json"),
        )
        return UserNotificationPreferences.model_validate(data)

    async def send_test_notification(
        self,
        category: NotificationAlertCategory,
        message: str | None = None,
    ) -> dict[str, object]:
        """Trigger a synthetic test alert on the remote controller.

        Args:
            category: Target notification routing category to test.
            message: Optional custom test message body.

        Returns:
            Delivery summary dict from ``POST /v1/cluster/notifications/test``.

        Raises:
            HexaqueueError: If the controller request fails or denies access.
        """
        data = await self._request(
            "POST",
            "/v1/cluster/notifications/test",
            json_body={"category": category.value, "message": message},
        )
        if isinstance(data, dict):
            return dict(data)
        return {
            "delivered": False,
            "category": category.value,
            "target_count": 0,
        }

    async def get_collateral_gc_config(self) -> CollateralGcSettingsStatus:
        """Fetch active CAS collateral GC config and drift metadata from remote controller."""
        data = await self._request("GET", "/v1/collateral/gc")
        return CollateralGcSettingsStatus.model_validate(data)

    async def get_infra_logs(
        self,
        *,
        source: InfraLogSource = InfraLogSource.ALL,
        node_id: str | None = None,
        ip_address: str | None = None,
        text: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 100,
    ) -> InfraLogQueryResult:
        """Fetch read-only infrastructure logs from ``GET /v1/cluster/infra-logs``.

        Args:
            source: Log source filter (``all``, ``worker_journal``, or ``flow_log``).
            node_id: Optional worker node ID or hostname filter.
            ip_address: Optional IP address filter.
            text: Optional substring filter.
            since: Optional ISO 8601 UTC start timestamp.
            until: Optional ISO 8601 UTC end timestamp.
            limit: Maximum number of entries to return.

        Returns:
            InfraLogQueryResult containing normalized entries and backend status.

        Raises:
            HexaqueueError: If the controller request fails or denies access.
        """
        params: dict[str, Any] = {"source": source.value, "limit": limit}
        if node_id:
            params["node_id"] = node_id
        if ip_address:
            params["ip_address"] = ip_address
        if text:
            params["text"] = text
        if since:
            params["since"] = since
        if until:
            params["until"] = until
        qs = urlencode(params)
        data = await self._request("GET", f"/v1/cluster/infra-logs?{qs}")
        return InfraLogQueryResult.model_validate(data)

    async def update_collateral_gc_config(
        self,
        payload: dict[str, Any],
    ) -> CollateralGcSettingsStatus:
        """Persist and hot-reconfigure CAS collateral GC settings on remote controller."""
        data = await self._request("PUT", "/v1/collateral/gc", json_body=payload)
        return CollateralGcSettingsStatus.model_validate(data)
