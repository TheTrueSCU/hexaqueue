"""Node and burst-pool table columns and row builders."""

from __future__ import annotations

from typing import Any

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse

NODE_TABLE_COLUMNS: list[dict[str, object]] = [
    {
        "name": "worker_id",
        "label": "Node / Worker ID",
        "field": "worker_id",
        "sortable": True,
        "align": "left",
    },
    {
        "name": "trust_tier",
        "label": "Trust Tier",
        "field": "trust_tier",
        "sortable": True,
        "align": "center",
    },
    {
        "name": "active_jobs",
        "label": "Active Jobs",
        "field": "active_jobs",
        "sortable": True,
        "align": "center",
    },
    {
        "name": "cpu_pct",
        "label": "CPU %",
        "field": "cpu_pct",
        "sortable": True,
        "align": "right",
    },
    {
        "name": "ram_usage",
        "label": "RAM (Used / Total)",
        "field": "ram_usage",
        "sortable": True,
        "align": "right",
    },
    {
        "name": "load_1m",
        "label": "Load (1m)",
        "field": "load_1m",
        "sortable": True,
        "align": "right",
    },
    {
        "name": "last_seen",
        "label": "Last Heartbeat",
        "field": "last_seen",
        "sortable": True,
        "align": "left",
    },
    {
        "name": "ttl",
        "label": "TTL",
        "field": "ttl",
        "sortable": True,
        "align": "left",
    },
    {
        "name": "actions",
        "label": "Actions",
        "field": "actions",
        "sortable": False,
        "align": "right",
    },
]


BURST_POOL_COLUMNS: list[dict[str, object]] = [
    {
        "name": "priority",
        "label": "Priority",
        "field": "priority",
        "sortable": True,
        "align": "center",
    },
    {
        "name": "pool_label",
        "label": "Pool ID / Label",
        "field": "pool_label",
        "sortable": True,
        "align": "left",
    },
    {
        "name": "desired",
        "label": "Desired",
        "field": "desired",
        "sortable": True,
        "align": "right",
    },
    {
        "name": "current",
        "label": "Current",
        "field": "current",
        "sortable": True,
        "align": "right",
    },
    {
        "name": "ready",
        "label": "Ready",
        "field": "ready",
        "sortable": True,
        "align": "right",
    },
    {
        "name": "circuit_state",
        "label": "Circuit State",
        "field": "circuit_state",
        "sortable": True,
        "align": "left",
    },
    {
        "name": "idle_ttl",
        "label": "Idle TTL",
        "field": "idle_ttl",
        "sortable": True,
        "align": "right",
    },
    {
        "name": "last_decision",
        "label": "Last Decision",
        "field": "last_decision",
        "sortable": True,
        "align": "left",
    },
]


def _is_baseline_worker(worker_id: str) -> bool:
    """Return True if ``worker_id`` identifies a fixed controller-host baseline worker."""
    lowered = worker_id.lower()
    return lowered.startswith("baseline-") or "-baseline-" in lowered


def _ordered_pool_ids(scaling: ClusterScalingSnapshot | None) -> list[str]:
    """Return configured burst pool IDs in priority order without duplicates."""
    if scaling is None:
        return []
    ordered: list[str] = []
    for pid in scaling.pool_ids:
        if pid and pid not in ordered:
            ordered.append(pid)
    for pid in scaling.pool_states:
        if pid and pid not in ordered:
            ordered.append(pid)
    for pid in scaling.pool_circuits:
        if pid and pid not in ordered:
            ordered.append(pid)
    fallback_id = scaling.pool_id or (
        scaling.pool_state.pool_id if scaling.pool_state is not None else None
    )
    if fallback_id and fallback_id not in ordered:
        ordered.append(fallback_id)
    return ordered


def _pool_states_map(
    scaling: ClusterScalingSnapshot | None,
) -> dict[str, Any]:
    """Return per-pool state mapping, falling back to scalar ``pool_state``."""
    if scaling is None:
        return {}
    if scaling.pool_states:
        return dict(scaling.pool_states)
    if scaling.pool_state is not None:
        pid = scaling.pool_state.pool_id or scaling.pool_id or "default"
        return {pid: scaling.pool_state}
    return {}


def _total_desired_nodes(scaling: ClusterScalingSnapshot | None) -> int:
    """Return total desired burst nodes summed across all configured pools."""
    states = _pool_states_map(scaling)
    return sum(int(ps.desired_nodes) for ps in states.values())


def _total_current_nodes(scaling: ClusterScalingSnapshot | None) -> int:
    """Return total provisioned burst nodes summed across all configured pools."""
    states = _pool_states_map(scaling)
    return sum(int(ps.current_nodes) for ps in states.values())


def _total_ready_nodes(scaling: ClusterScalingSnapshot | None) -> int:
    """Return total ready burst nodes summed across all configured pools."""
    states = _pool_states_map(scaling)
    return sum(int(ps.ready_nodes) for ps in states.values())


def _format_pool_label(
    pool_id: str,
    pool_state: Any | None,
    *,
    show_csp_details: bool = False,
) -> str:
    """Format a pool label honoring ``show_csp_details`` (CSP Native toggle)."""
    display_name = str(getattr(pool_state, "display_name", "") or "").strip()
    short_id = (
        f"{pool_id[:16]}…{pool_id[-8:]}"
        if pool_id.startswith("ocid1.") and len(pool_id) > 28
        else pool_id
    )
    tags = sorted(getattr(pool_state, "capability_tags", ()) or ())
    if not show_csp_details and display_name:
        return display_name
    if tags:
        return f"{short_id} ({', '.join(tags)})"
    return short_id


def _format_pool_circuit(circuit: dict[str, Any] | None) -> str:
    """Format a pool's circuit-breaker status string."""
    c_state = str((circuit or {}).get("state", "CLOSED")).upper()
    retry_after = float((circuit or {}).get("retry_after_seconds") or 0.0)
    trips = int((circuit or {}).get("trip_count") or 0)
    parts = [c_state]
    if c_state == "OPEN" and retry_after > 0:
        parts.append(f"({retry_after:.0f}s)")
    if trips > 0:
        parts.append(f"· trips={trips}")
    return " ".join(parts)


def _format_pool_decision(scaling: ClusterScalingSnapshot, pool_id: str) -> str:
    """Format the latest autoscaler decision string for a given pool."""
    dec = scaling.pool_decisions.get(pool_id)
    if (
        dec is None
        and scaling.last_decision is not None
        and scaling.last_decision.pool_id == pool_id
    ):
        dec = scaling.last_decision
    return f"{dec.action} — {dec.reason}" if dec is not None else "—"


def build_burst_pool_rows(
    scaling: ClusterScalingSnapshot | None,
    *,
    show_csp_details: bool = False,
) -> list[dict[str, object]]:
    """Transform ClusterScalingSnapshot into priority-ordered burst pool table rows.

    Args:
        scaling: Cached ClusterScalingSnapshot, or None if unavailable.
        show_csp_details: When ``True``, reveal raw CSP pool IDs and tags instead
            of human-readable ``display_name`` values.

    Returns:
        List of row dictionaries ordered by configured pool priority.
    """
    if scaling is None:
        return []
    pool_ids = _ordered_pool_ids(scaling)
    states_map = _pool_states_map(scaling)
    rows: list[dict[str, object]] = []
    for idx, pid in enumerate(pool_ids):
        ps = states_map.get(pid)
        circuit = scaling.pool_circuits.get(pid) or (
            scaling.pool_circuit if idx == 0 else {}
        )
        rows.append(
            {
                "priority": idx + 1,
                "pool_id": pid,
                "pool_label": _format_pool_label(
                    pid, ps, show_csp_details=show_csp_details
                ),
                "desired": ps.desired_nodes if ps is not None else 0,
                "current": ps.current_nodes if ps is not None else 0,
                "ready": ps.ready_nodes if ps is not None else 0,
                "circuit_state": _format_pool_circuit(circuit),
                "idle_ttl": f"{ps.idle_drain_seconds}s" if ps is not None else "—",
                "last_decision": _format_pool_decision(scaling, pid),
            }
        )
    return rows


def _format_ttl_tooltip(pulse: NodeTelemetryPulse) -> str:
    """Build detailed TTL and heartbeat liveness tooltip text for a worker row."""
    parts: list[str] = []
    if pulse.heartbeat_ttl_seconds is not None:
        parts.append(f"Heartbeat expiry: {pulse.heartbeat_ttl_seconds:.1f}s / 60s")
    if pulse.idle_since is not None:
        parts.append(
            f"Idle since: {pulse.idle_since.strftime('%Y-%m-%d %H:%M:%S UTC')}"
        )
    if pulse.idle_ttl_seconds is not None:
        parts.append(f"Warm-idle pool TTL: {pulse.idle_ttl_seconds}s")
    return " | ".join(parts) if parts else "Worker TTL & heartbeat liveness"


def _extract_identity_teams(identity: object) -> set[str]:
    """Extract normalized team IDs from ``identity.teams``, ``attributes``, or ``claims``."""
    raw_teams = getattr(identity, "teams", None)
    if raw_teams is None:
        attrs = getattr(identity, "attributes", None) or {}
        raw_teams = attrs.get("teams") if isinstance(attrs, dict) else None
    if raw_teams is None:
        claims = getattr(identity, "claims", None) or {}
        raw_teams = claims.get("teams") if isinstance(claims, dict) else None
    return {str(t).strip() for t in (raw_teams or ()) if str(t).strip()}


def filter_nodes_for_identity(
    nodes: list[NodeTelemetryPulse],
    identity: Any | None,
) -> list[NodeTelemetryPulse]:
    """Filter visible worker nodes based on the authenticated user's role and ownership.

    Args:
        nodes: All active worker ``NodeTelemetryPulse`` records.
        identity: Optional authenticated operator ``Identity``.

    Returns:
        All nodes for admins (or when ``identity`` is ``None`` in legacy calls);
        for non-admin users, only their own ``PERSONAL`` nodes and matching
        ``TEAM`` nodes.

    Notes/Architectural Intent:
        Prevents non-admin users from discovering other users' personal
        workstations or cluster-wide shared/cloud workers in the dashboard.
    """
    if identity is None:
        return list(nodes)
    role_names = {str(r).lower() for r in (getattr(identity, "roles", ()) or ())}
    if "admin" in role_names:
        return list(nodes)

    user_id = str(getattr(identity, "user_id", "") or "").strip()
    user_teams = _extract_identity_teams(identity)

    visible: list[NodeTelemetryPulse] = []
    for pulse in nodes:
        labels = getattr(pulse, "labels", None) or {}
        if not isinstance(labels, dict):
            labels = {}
        tier = str(
            getattr(pulse, "trust_tier", None) or labels.get("trust_tier") or ""
        ).upper()
        owner_id = str(
            getattr(pulse, "owner_id", None) or labels.get("owner_id") or ""
        ).strip()
        team_id = str(
            getattr(pulse, "team_id", None) or labels.get("team_id") or ""
        ).strip()

        if owner_id and user_id and owner_id == user_id:
            visible.append(pulse)
            continue
        if tier == "TEAM" and team_id and team_id in user_teams:
            visible.append(pulse)
            continue
        # Fallback for legacy personal nodes whose worker_id is "<owner>-##"
        if (
            not owner_id
            and user_id
            and pulse.worker_id.startswith(f"{user_id}-")
            and tier in ("", "PERSONAL")
        ):
            visible.append(pulse)
    return visible


def build_node_rows(
    nodes: list[NodeTelemetryPulse],
    jobs: list[JobSpec] | None = None,
    *,
    scaling: ClusterScalingSnapshot | None = None,
    include_provisioning_ghosts: bool = True,
) -> list[dict[str, object]]:
    """Transform NodeTelemetryPulse records into sortable ui.table rows.

    Args:
        nodes: List of worker NodeTelemetryPulse snapshots.
        jobs: Optional list of JobSpec instances to resolve active job IDs per worker.
        scaling: Optional ClusterScalingSnapshot to append ghost provisioning rows.
        include_provisioning_ghosts: Whether to include unregistered provisioning rows.

    Returns:
        List of row dictionaries for NiceGUI ``ui.table``.
    """
    leased_by_worker: dict[str, list[str]] = {}
    for job in jobs or []:
        if job.assigned_worker_id and str(job.state) in (
            "RUNNING",
            "PROVISIONING",
            "CLEANUP",
        ):
            leased_by_worker.setdefault(job.assigned_worker_id, []).append(job.id)

    rows: list[dict[str, object]] = []
    for pulse in nodes:
        leased = leased_by_worker.get(pulse.worker_id, [])
        active_label = (
            f"{pulse.active_jobs} ({', '.join(leased)})"
            if leased
            else str(pulse.active_jobs)
        )
        rows.append(
            {
                "worker_id": pulse.worker_id,
                "trust_tier": str(
                    getattr(pulse, "trust_tier", None) or "SHARED"
                ).upper(),
                "active_jobs": active_label,
                "cpu_pct": f"{pulse.cpu_utilization_pct:.1f}%",
                "ram_usage": f"{pulse.memory_used_mb} / {pulse.memory_total_mb} MB",
                "load_1m": f"{pulse.load_average[0]:.2f}",
                "last_seen": pulse.timestamp.strftime("%Y-%m-%d %H:%M:%S UTC"),
                "ttl": pulse.format_scale_down_ttl(),
                "ttl_tooltip": _format_ttl_tooltip(pulse),
                "is_ghost": False,
            }
        )

    if include_provisioning_ghosts and scaling is not None:
        burst_count = sum(1 for p in nodes if not _is_baseline_worker(p.worker_id))
        ghost_count = max(0, _total_desired_nodes(scaling) - burst_count)
        for idx in range(ghost_count):
            rows.append(
                {
                    "worker_id": f"provisioning-{idx + 1}",
                    "active_jobs": "PROVISIONING",
                    "cpu_pct": "—",
                    "ram_usage": "—",
                    "load_1m": "—",
                    "last_seen": "Awaiting registration",
                    "ttl": "Booting",
                    "ttl_tooltip": "Instance requested from CSP; awaiting worker registration",
                    "is_ghost": True,
                }
            )
    return rows


__all__ = [
    "_is_baseline_worker",
    "_ordered_pool_ids",
    "_pool_states_map",
    "_total_current_nodes",
    "_total_desired_nodes",
    "_total_ready_nodes",
    "build_burst_pool_rows",
    "build_node_rows",
    "BURST_POOL_COLUMNS",
    "filter_nodes_for_identity",
    "NODE_TABLE_COLUMNS",
]
