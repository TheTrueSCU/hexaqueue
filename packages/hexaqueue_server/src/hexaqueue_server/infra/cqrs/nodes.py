"""CQRS handlers for compute node registration, heartbeats, telemetry, and bastion sessions.

Notes/Architectural Intent:
    Orchestrates cluster topology, heartbeat pulse recording, worker node profiling,
    and elevated administrative bastion shell session management.
"""

import os
from datetime import UTC, datetime
from typing import Any

from hexaqueue_core.domain.cqrs import (
    CreateBastionSessionCommand,
    GetNodesQuery,
    HeartbeatNodeCommand,
    ListComputeNodesQuery,
    NodesReport,
    RegisterNodeCommand,
)
from hexaqueue_core.domain.exceptions import PermissionDeniedError
from hexaqueue_core.domain.node import (
    ComputeNodeProfile,
    NodeHealthState,
    NodeProvisioningTier,
)
from hexaqueue_core.ports.resources import NodeCapacity
from hexaqueue_server.infra.cqrs.common import BaseCqrsService
from hexaqueue_worker.domain.pty import PtySessionInfo
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse


class NodesCqrsMixin(BaseCqrsService):
    """Mixin implementing CQRS command and query handlers for compute nodes."""

    async def handle_create_bastion_session(
        self, cmd: CreateBastionSessionCommand
    ) -> PtySessionInfo:
        """Handle CreateBastionSessionCommand (requires explicit admin elevation).

        Args:
            cmd: Command payload.

        Returns:
            PtySessionInfo for bastion terminal.

        Raises:
            PermissionDeniedError: If not elevated.
        """
        if not cmd.elevate:
            msg = (
                f"Permission denied: Bastion shell access on node '{cmd.node_id}' "
                "requires explicit administrative elevation (--admin / elevate=true)."
            )
            raise PermissionDeniedError(msg)

        return PtySessionInfo(
            session_id=cmd.session_id,
            job_id=f"bastion-{cmd.node_id}",
            user_id=cmd.user_id,
            pid=max(1, os.getpid()),
            is_active=True,
        )

    @staticmethod
    def _build_coord_worker_pulse(
        coord: Any,
        reg: Any,
        active_leases: int,
        last_seen: datetime,
        now_utc: datetime,
    ) -> NodeTelemetryPulse:
        """Build a NodeTelemetryPulse for a SliceLeaseCoordinator-registered worker."""
        worker_id = str(getattr(reg, "worker_id", ""))
        memory_mb = int(getattr(reg, "memory_mb", 1) or 1)
        telem = (
            coord.get_worker_telemetry(worker_id)
            if hasattr(coord, "get_worker_telemetry")
            else {}
        )
        ttl_meta = (
            coord.get_worker_ttl_metadata(worker_id, now=now_utc)
            if hasattr(coord, "get_worker_ttl_metadata")
            else {}
        )
        raw_load = telem.get("load_average")
        load_avg = (
            (
                float(raw_load[0]),
                float(raw_load[1]),
                float(raw_load[2]),
            )
            if isinstance(raw_load, (list, tuple)) and len(raw_load) >= 3
            else (0.0, 0.0, 0.0)
        )
        return NodeTelemetryPulse(
            worker_id=worker_id,
            cpu_utilization_pct=float(telem.get("cpu_utilization_pct", 0.0)),
            load_average=load_avg,
            memory_total_mb=max(1, int(telem.get("memory_total_mb") or memory_mb or 1)),
            memory_used_mb=max(0, int(telem.get("memory_used_mb", 0))),
            scratch_total_mb=max(1, int(telem.get("scratch_total_mb") or 1)),
            scratch_used_mb=max(0, int(telem.get("scratch_used_mb", 0))),
            active_jobs=active_leases,
            gpu_metrics=[],
            timestamp=last_seen,
            worker_kind=ttl_meta.get("worker_kind"),
            idle_since=ttl_meta.get("idle_since"),
            scale_down_at=ttl_meta.get("scale_down_at"),
            idle_ttl_seconds=ttl_meta.get("idle_ttl_seconds"),
            heartbeat_ttl_seconds=ttl_meta.get("heartbeat_ttl_seconds"),
            trust_tier=(
                str(reg.trust_tier)
                if getattr(reg, "trust_tier", None) is not None
                else None
            ),
            owner_id=(
                str(reg.owner_id)
                if getattr(reg, "owner_id", None) is not None
                else None
            ),
            team_id=(
                str(reg.team_id) if getattr(reg, "team_id", None) is not None else None
            ),
            labels=dict(getattr(reg, "labels", None) or {}),
        )

    async def handle_get_nodes(self, qry: GetNodesQuery) -> list[NodeTelemetryPulse]:
        """Handle GetNodesQuery.

        Args:
            qry: Query payload.

        Returns:
            List of registered NodeTelemetryPulse records, merging static nodes
            and active pull-leased burst workers from SliceLeaseCoordinator.
        """
        if self.nodes:
            return self.nodes

        list_pulses = getattr(self.controller, "list_node_pulses", None)
        if callable(list_pulses):
            return await list_pulses()

        pulses: dict[str, NodeTelemetryPulse] = {}
        now_utc = datetime.now(UTC)
        for node in await self.controller.list_nodes():
            total_ram = max(1, node.capacity.total_ram_mb) if node.capacity else 1
            avail_ram = node.capacity.available_ram_mb if node.capacity else total_ram
            lowered_id = node.node_id.lower()
            is_baseline = (
                lowered_id.startswith("baseline-") or "-baseline-" in lowered_id
            )
            elapsed_hb = max(0.0, (now_utc - node.last_heartbeat_at).total_seconds())
            pulses[node.node_id] = NodeTelemetryPulse(
                worker_id=node.node_id,
                cpu_utilization_pct=0.0,
                memory_total_mb=total_ram,
                memory_used_mb=max(0, total_ram - avail_ram),
                scratch_total_mb=1,
                scratch_used_mb=0,
                active_jobs=len(node.active_job_ids),
                gpu_metrics=[],
                timestamp=node.last_heartbeat_at,
                worker_kind="baseline" if is_baseline else "burst",
                heartbeat_ttl_seconds=round(max(0.0, 60.0 - elapsed_hb), 1),
            )

        coord = getattr(self.controller, "_lease_coordinator", None)
        if coord is not None and hasattr(coord, "list_active_workers"):
            for reg, active_leases, last_seen in coord.list_active_workers():
                pulses[reg.worker_id] = self._build_coord_worker_pulse(
                    coord, reg, active_leases, last_seen, now_utc
                )

        return list(pulses.values())

    async def handle_register_node(self, cmd: RegisterNodeCommand) -> None:
        """Handle RegisterNodeCommand.

        Args:
            cmd: Command payload.

        Raises:
            PermissionDeniedError: If unauthorized non-worker caller attempts registration without elevation.
        """
        is_worker = cmd.user_id.startswith("worker") or cmd.user_id in (
            cmd.profile.node_id,
            "system",
        )
        if not cmd.elevate and not is_worker:
            msg = (
                f"Permission denied: Registration of node '{cmd.profile.node_id}' "
                "requires worker credentials or explicit administrative elevation."
            )
            raise PermissionDeniedError(msg)

        await self.controller.register_node(cmd.profile)

    async def handle_heartbeat_node(
        self, cmd: HeartbeatNodeCommand
    ) -> ComputeNodeProfile:
        """Handle HeartbeatNodeCommand.

        Args:
            cmd: Command payload.

        Returns:
            Updated ComputeNodeProfile.

        Raises:
            PermissionDeniedError: If unauthorized caller attempts to spoof worker heartbeat.
        """
        is_worker = cmd.user_id.startswith("worker") or cmd.user_id in (
            cmd.worker_id,
            "system",
        )
        if not cmd.elevate and not is_worker:
            msg = (
                f"Permission denied: Emitting heartbeat for node '{cmd.worker_id}' "
                "requires worker credentials or explicit administrative elevation."
            )
            raise PermissionDeniedError(msg)

        return await self.controller.heartbeat_node(
            worker_id=cmd.worker_id,
            active_job_ids=cmd.active_job_ids,
            cached_collateral_hashes=cmd.cached_collateral_hashes,
        )

    async def handle_list_compute_nodes(
        self, qry: ListComputeNodesQuery
    ) -> NodesReport:
        """Handle ListComputeNodesQuery.

        Args:
            qry: Query payload.

        Returns:
            NodesReport detailing registered compute worker nodes, including
            ephemeral pull-leased burst workers from SliceLeaseCoordinator.
        """
        nodes = list(await self.controller.list_nodes())
        seen_ids = {n.node_id for n in nodes}

        coord = getattr(self.controller, "_lease_coordinator", None)
        if coord is not None and hasattr(coord, "list_active_workers"):
            for reg, active_leases, last_seen in coord.list_active_workers():
                if reg.worker_id in seen_ids:
                    continue
                provider = reg.labels.get("provider", "oci")
                tier = (
                    NodeProvisioningTier.EPHEMERAL
                    if "pool" in reg.labels or provider.lower() != "local"
                    else NodeProvisioningTier.STATIC
                )
                nodes.append(
                    ComputeNodeProfile(
                        node_id=reg.worker_id,
                        tier=tier,
                        health_state=NodeHealthState.HEALTHY,
                        provider=provider,
                        arch=reg.labels.get("arch", "arm64"),
                        capacity=NodeCapacity(
                            node_id=reg.worker_id,
                            total_cpus=reg.ocpus,
                            available_cpus=max(0, reg.ocpus - active_leases),
                            total_ram_mb=reg.memory_mb,
                            available_ram_mb=reg.memory_mb,
                        ),
                        last_heartbeat_at=last_seen,
                        registered_at=reg.registered_at,
                    )
                )
        return NodesReport(nodes=nodes, total_nodes=len(nodes))


__all__ = [
    "NodesCqrsMixin",
]
