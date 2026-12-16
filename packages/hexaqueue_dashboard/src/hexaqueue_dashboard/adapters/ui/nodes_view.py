"""Active compute nodes table and diagrams-generated cluster topology SVG view.

Notes/Architectural Intent:
    Renders live worker node telemetry (`NodeTelemetryPulse`) as an interactive
    table alongside an up-to-date `diagrams`-generated cluster topology SVG
    showing the controller, Oracle ADB, Object Storage CAS, and active workers.
"""

from __future__ import annotations

import base64
import html
import logging
import re
import tempfile
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from uuid import uuid4

from diagrams import Cluster, Diagram
from diagrams.oci.compute import VM
from diagrams.oci.database import Autonomous
from diagrams.oci.storage import ObjectStorage
from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import (
    action_group_row,
    build_mobile_card_slot,
    configure_responsive_drawer,
    create_responsive_table,
    dispatch_command,
    dispatch_query,
    render_kv_strip,
)
from nicegui import ui

from hexaqueue_core.domain.cqrs import (
    CreateBastionSessionCommand,
    GetNotificationSettingsQuery,
    GetUserNotificationPreferencesQuery,
    ReconcileCapacityCommand,
    SendTestNotificationCommand,
    SetClusterIntakeCommand,
    UpdateNotificationSettingsCommand,
    UpdateUserNotificationPreferencesCommand,
)
from hexaqueue_core.domain.infra_logs import InfraLogQueryResult, InfraLogSource
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationOwnershipScope,
    NotificationTrigger,
)
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_dashboard.adapters.ui.state import DrawerUIState
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse

_logger = logging.getLogger(__name__)
_TOPOLOGY_SVG_CACHE: dict[tuple[str, ...], str] = {}

NODE_TABLE_COLUMNS: list[dict[str, object]] = [
    {
        "name": "worker_id",
        "label": "Node / Worker ID",
        "field": "worker_id",
        "sortable": True,
        "align": "left",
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


def _format_pool_label(pool_id: str, pool_state: Any | None) -> str:
    """Format a concise human-readable pool label with optional capability tags."""
    short_id = (
        f"{pool_id[:16]}…{pool_id[-8:]}"
        if pool_id.startswith("ocid1.") and len(pool_id) > 28
        else pool_id
    )
    tags = sorted(getattr(pool_state, "capability_tags", ()) or ())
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
) -> list[dict[str, object]]:
    """Transform ClusterScalingSnapshot into priority-ordered burst pool table rows.

    Args:
        scaling: Cached ClusterScalingSnapshot, or None if unavailable.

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
                "pool_label": _format_pool_label(pid, ps),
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


_IMAGE_HREF_RE = re.compile(r'(xlink:href|href)="([^"]+\.png)"')


def _inline_svg_images(svg_text: str) -> str:
    """Embed referenced local PNG icon files as base64 data URIs in an SVG.

    Args:
        svg_text: Raw SVG markup generated by Graphviz `dot`.

    Returns:
        SVG markup with self-contained ``data:image/png;base64,...`` URIs.

    Notes/Architectural Intent:
        Graphviz emits local filesystem paths for `diagrams` PNG icons, which
        browsers cannot fetch over HTTP. Inlining them keeps the SVG
        self-contained.
    """

    def _replace(match: re.Match[str]) -> str:
        attr, raw_path = match.group(1), match.group(2)
        icon_file = Path(raw_path)
        if not icon_file.is_file():
            return match.group(0)
        encoded = base64.b64encode(icon_file.read_bytes()).decode("ascii")
        return f'{attr}="data:image/png;base64,{encoded}"'

    return _IMAGE_HREF_RE.sub(_replace, svg_text)


def _is_baseline_worker(worker_id: str) -> bool:
    """Return True if ``worker_id`` identifies a fixed controller-host baseline worker."""
    lowered = worker_id.lower()
    return lowered.startswith("baseline-") or "-baseline-" in lowered


def _topology_scaling_parts(
    scaling: ClusterScalingSnapshot | None,
) -> tuple[bool, str, int, str]:
    """Extract structural scaling metadata ``(has_pool, pool_state, desired, circuit)``."""
    if scaling is None:
        return False, "NONE", 0, "CLOSED"
    has_pool = bool(
        scaling.pool_id
        or scaling.pool_ids
        or scaling.pool_state is not None
        or scaling.pool_states
    )
    pool_state = scaling.csp_lifecycle_state or scaling.scaling_status or "IDLE"
    desired = _total_desired_nodes(scaling)
    circuit = str((scaling.pool_circuit or {}).get("state", "CLOSED")).upper()
    return has_pool, pool_state, desired, circuit


def _fallback_topology_svg(
    nodes: list[NodeTelemetryPulse],
    scaling: ClusterScalingSnapshot | None = None,
) -> str:
    """Return an accessible fallback SVG when Graphviz `dot` is unavailable."""
    baseline_ids = sorted(
        pulse.worker_id for pulse in nodes if _is_baseline_worker(pulse.worker_id)
    )
    pool_ids = sorted(
        pulse.worker_id for pulse in nodes if not _is_baseline_worker(pulse.worker_id)
    )
    has_pool, _pool_state, desired_nodes, circuit_state = _topology_scaling_parts(
        scaling
    )
    sections: list[str] = []
    y_cursor = 20
    if baseline_ids:
        sections.append(
            f'<rect x="450" y="{y_cursor}" width="170" height="28" rx="6" fill="#0369a1"/>'
            f'<text x="535" y="{y_cursor + 19}" text-anchor="middle" fill="#ffffff" '
            f'font-size="13">Baseline ({len(baseline_ids)})</text>'
        )
        y_cursor += 34
        for wid in baseline_ids:
            sections.append(
                f'<rect x="450" y="{y_cursor}" width="170" height="24" rx="4" '
                'fill="#075985"/>'
                f'<text x="535" y="{y_cursor + 16}" text-anchor="middle" '
                f'fill="#ffffff" font-size="11">{html.escape(wid)}</text>'
            )
            y_cursor += 30
        y_cursor += 8
    if pool_ids or has_pool:
        circuit_tag = (
            f" [CIRCUIT {circuit_state}]"
            if circuit_state in ("OPEN", "HALF_OPEN")
            else ""
        )
        header_fill = "#b91c1c" if circuit_state == "OPEN" else "#15803d"
        header_label = (
            f"Burst Worker Pool ({len(pool_ids)}/{desired_nodes}){circuit_tag}"
            if has_pool
            else f"Workers ({len(pool_ids)})"
        )
        sections.append(
            f'<rect x="450" y="{y_cursor}" width="170" height="28" rx="6" fill="{header_fill}"/>'
            f'<text x="535" y="{y_cursor + 19}" text-anchor="middle" fill="#ffffff" '
            f'font-size="11">{html.escape(header_label)}</text>'
        )
        y_cursor += 34
        for wid in pool_ids:
            sections.append(
                f'<rect x="450" y="{y_cursor}" width="170" height="24" rx="4" '
                'fill="#166534"/>'
                f'<text x="535" y="{y_cursor + 16}" text-anchor="middle" '
                f'fill="#ffffff" font-size="11">{html.escape(wid)}</text>'
            )
            y_cursor += 30
        missing_count = max(0, desired_nodes - len(pool_ids))
        for idx in range(missing_count):
            label = (
                f"provisioning-{idx + 1} (stalled)"
                if scaling is not None and scaling.scaling_status == "STALLED"
                else f"provisioning-{idx + 1}"
            )
            sections.append(
                f'<rect x="450" y="{y_cursor}" width="170" height="24" rx="4" '
                'fill="#1e293b" stroke="#f59e0b" stroke-dasharray="4 3"/>'
                f'<text x="535" y="{y_cursor + 16}" text-anchor="middle" '
                f'fill="#fef3c7" font-size="11">{html.escape(label)}</text>'
            )
            y_cursor += 30
        if not pool_ids and missing_count == 0 and has_pool:
            sections.append(
                f'<rect x="450" y="{y_cursor}" width="170" height="24" rx="4" '
                'fill="#1e293b" stroke="#64748b" stroke-dasharray="4 3"/>'
                f'<text x="535" y="{y_cursor + 16}" text-anchor="middle" '
                'fill="#e2e8f0" font-size="11">Scale-to-zero (0 nodes)</text>'
            )
            y_cursor += 30
    height = max(160, y_cursor + 16)
    worker_section = "".join(sections)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 {height}" '
        'aria-hidden="true" '
        'style="width:100%;max-width:640px;height:auto;">'
        f'<rect width="640" height="{height}" fill="#ffffff" rx="8"/>'
        '<rect x="20" y="50" width="160" height="60" rx="6" fill="#1d4ed8"/>'
        '<text x="100" y="85" text-anchor="middle" fill="#ffffff" font-size="13">'
        "Controller</text>"
        '<rect x="240" y="20" width="160" height="50" rx="6" fill="#0f766e"/>'
        '<text x="320" y="50" text-anchor="middle" fill="#ffffff" font-size="13">'
        "Oracle ADB</text>"
        '<rect x="240" y="90" width="160" height="50" rx="6" fill="#374151"/>'
        '<text x="320" y="120" text-anchor="middle" fill="#ffffff" font-size="13">'
        "Object Storage</text>"
        f"{worker_section}"
        "</svg>"
    )


def _render_burst_pool_cluster(
    controller: Any,
    pool_nodes: list[NodeTelemetryPulse],
    *,
    has_pool: bool,
    desired_nodes: int,
    circuit_state: str,
    scaling: ClusterScalingSnapshot | None,
) -> None:
    """Render the Burst Worker Pool cluster inside the topology Diagram."""
    circuit_tag = (
        f" [CIRCUIT {circuit_state}]" if circuit_state in ("OPEN", "HALF_OPEN") else ""
    )
    cluster_title = (
        f"Burst Worker Pool ({len(pool_nodes)}/{desired_nodes}){circuit_tag}"
        if has_pool
        else f"Burst Worker Pool ({len(pool_nodes)})"
    )
    with Cluster(cluster_title):
        for pulse in pool_nodes:
            controller >> VM(pulse.worker_id)
        missing_count = max(0, desired_nodes - len(pool_nodes))
        for idx in range(missing_count):
            suffix = (
                " [STALLED]"
                if scaling is not None and scaling.scaling_status == "STALLED"
                else " [PROVISIONING]"
            )
            controller >> VM(f"provisioning-{idx + 1}{suffix}")
        if not pool_nodes and missing_count == 0 and has_pool:
            controller >> VM("Scale-to-zero\n(0 nodes)")


def generate_cluster_topology_svg(
    nodes: list[NodeTelemetryPulse],
    jobs: list[JobSpec] | None = None,
    *,
    force_refresh: bool = False,
    scaling: ClusterScalingSnapshot | None = None,
) -> str:
    """Generate an up-to-date cluster topology SVG using `diagrams`.

    Args:
        nodes: Active worker NodeTelemetryPulse records.
        jobs: Optional JobSpec list (reserved for API compatibility).
        force_refresh: Bypass the structural worker-set cache and regenerate.
        scaling: Optional ClusterScalingSnapshot to render Burst Worker Pool
            scale-to-zero, provisioning, and circuit-breaker state.

    Returns:
        Inline SVG markup string representing controller, ADB, CAS, and workers.

    Notes/Architectural Intent:
        Caches the rendered SVG by ``(worker_ids, pool_state_label, desired_nodes,
        circuit_state)`` and omits volatile timers and credit counters so 2s
        telemetry heartbeats update the table in place without re-invoking Graphviz.
    """
    _ = jobs
    has_pool, pool_state_label, desired_nodes, circuit_state = _topology_scaling_parts(
        scaling
    )
    cache_key = (
        *sorted(pulse.worker_id for pulse in nodes),
        f"pool:{pool_state_label}",
        f"desired:{desired_nodes}",
        f"circuit:{circuit_state}",
    )
    if not force_refresh and cache_key in _TOPOLOGY_SVG_CACHE:
        return _TOPOLOGY_SVG_CACHE[cache_key]

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_base = str(Path(tmpdir) / "hexaqueue_topology")
            with Diagram(
                "Hexaqueue Cluster Topology",
                filename=out_base,
                outformat="svg",
                show=False,
                direction="LR",
            ):
                controller = VM("Controller\n(hexaqueue-server)")
                adb = Autonomous("Oracle ADB\n(hexaqueue_tp)")
                cas = ObjectStorage("Collateral CAS\n(OCI Bucket)")
                controller >> adb
                controller >> cas

                baseline_nodes = sorted(
                    (p for p in nodes if _is_baseline_worker(p.worker_id)),
                    key=lambda n: n.worker_id,
                )
                pool_nodes = sorted(
                    (p for p in nodes if not _is_baseline_worker(p.worker_id)),
                    key=lambda n: n.worker_id,
                )
                if baseline_nodes:
                    with Cluster(f"Baseline Workers ({len(baseline_nodes)})"):
                        for pulse in baseline_nodes:
                            controller >> VM(pulse.worker_id)
                if pool_nodes or has_pool:
                    _render_burst_pool_cluster(
                        controller,
                        pool_nodes,
                        has_pool=has_pool,
                        desired_nodes=desired_nodes,
                        circuit_state=circuit_state,
                        scaling=scaling,
                    )

            svg_path = Path(f"{out_base}.svg")
            if svg_path.is_file():
                svg_text = svg_path.read_text(encoding="utf-8")
                svg_start = svg_text.find("<svg")
                raw_svg = svg_text[svg_start:] if svg_start != -1 else svg_text
                inlined = _inline_svg_images(raw_svg)
                _TOPOLOGY_SVG_CACHE[cache_key] = inlined
                return inlined
    except Exception as exc:
        _logger.debug("Falling back to static topology SVG: %s", exc)
    return _fallback_topology_svg(nodes, scaling=scaling)


def record_node_metrics_samples(
    history: dict[str, list[dict[str, float | str]]],
    nodes: list[NodeTelemetryPulse],
    *,
    max_samples: int = 20,
) -> None:
    """Append current telemetry snapshots into a bounded per-worker buffer.

    Args:
        history: Mutable mapping of ``worker_id`` -> recent sample dicts.
        nodes: Latest ``NodeTelemetryPulse`` list from the cluster snapshot.
        max_samples: Maximum number of samples retained per worker node.

    Notes/Architectural Intent:
        Deduplicates consecutive samples sharing the exact same heartbeat
        timestamp so SSE refreshes without new worker heartbeats do not
        inflate or flatten the metrics histogram.
    """
    for pulse in nodes:
        ts_label = pulse.timestamp.strftime("%H:%M:%S")
        samples = history.setdefault(pulse.worker_id, [])
        if samples and samples[-1].get("ts") == ts_label:
            continue
        ram_pct = (
            (pulse.memory_used_mb / pulse.memory_total_mb) * 100.0
            if pulse.memory_total_mb > 0
            else 0.0
        )
        samples.append(
            {
                "cpu": round(float(pulse.cpu_utilization_pct), 1),
                "ram_pct": round(ram_pct, 1),
                "load_1m": round(float(pulse.load_average[0]), 2),
                "ts": ts_label,
            }
        )
        if len(samples) > max_samples:
            del samples[: len(samples) - max_samples]


def build_node_metrics_histogram_svg(
    samples: list[dict[str, float | str]],
    *,
    metric_key: str = "cpu",
    label: str = "CPU %",
    bar_color: str = "#38bdf8",
) -> str:
    """Render an accessible inline SVG bar histogram of recent node metrics.

    Args:
        samples: Ordered telemetry sample dicts from ``record_node_metrics_samples``.
        metric_key: Numeric key in each sample dict (e.g. ``"cpu"`` or ``"ram_pct"``).
        label: Human-readable metric title rendered in the SVG aria-label.
        bar_color: Hex fill color for histogram bars.

    Returns:
        Inline SVG string with ``role="img"`` and ``aria-label``.
    """
    width = 320
    height = 72
    if not samples:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'role="img" aria-label="{html.escape(label)} histogram (no samples)">'
            f'<rect width="{width}" height="{height}" rx="6" fill="#0f172a"/>'
            '<text x="160" y="40" text-anchor="middle" fill="#cbd5e1" '
            'font-family="monospace" font-size="11">Awaiting telemetry samples</text>'
            "</svg>"
        )

    values = [max(0.0, min(100.0, float(s.get(metric_key, 0.0)))) for s in samples]
    bar_w = max(8, int((width - 20) / max(len(values), 1)) - 3)
    bars: list[str] = []
    for idx, val in enumerate(values):
        bar_h = max(3, int((val / 100.0) * (height - 20)))
        x_pos = 10 + idx * (bar_w + 3)
        y_pos = height - 8 - bar_h
        ts = html.escape(str(samples[idx].get("ts", "")))
        bars.append(
            f'<rect x="{x_pos}" y="{y_pos}" width="{bar_w}" height="{bar_h}" '
            f'rx="2" fill="{bar_color}"><title>{ts}: {val:.1f}%</title></rect>'
        )
    latest = values[-1]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'role="img" aria-label="{html.escape(label)} recent metrics histogram '
        f'(latest {latest:.1f}%)">'
        f'<rect width="{width}" height="{height}" rx="6" fill="#0f172a"/>'
        f"{''.join(bars)}</svg>"
    )


def _render_bastion_launcher(
    pipeline: ExecutionPipeline | None,
    identity: Identity | None,
    worker_id: str,
    *,
    auto_launch: bool = False,
) -> None:
    """Render Bastion Session Launcher button and output container inside node drawer."""
    ui.label("Bastion Session Launcher").classes("text-sm font-semibold mt-4")
    controls_box = ui.column().classes("w-full gap-2 mt-1")

    def _close_bastion() -> None:
        _render_controls(active_info=None, error_msg=None)

    def _render_controls(
        *, active_info: Any = None, error_msg: str | None = None
    ) -> None:
        controls_box.clear()
        with controls_box:
            if error_msg:
                ui.label(f"Bastion launch denied/failed: {error_msg}").classes(
                    "text-xs text-red-400"
                )
            if active_info is not None:
                cli_cmd = (
                    f"hq node ssh {worker_id} --user {active_info.user_id} --admin"
                )
                ui.label(
                    f"Session {active_info.session_id} active "
                    f"(PID {active_info.pid}, user {active_info.user_id})"
                ).classes("text-xs text-emerald-300 font-mono")
                ui.html(
                    '<pre aria-label="Bastion CLI command" '
                    'style="background-color:#0f172a;color:#f8fafc;padding:8px;'
                    'border-radius:6px;font-size:0.75rem;overflow-x:auto;">'
                    f"{html.escape(cli_cmd)}</pre>",
                    sanitize=False,
                )
                ui.button(
                    "Close Bastion Session",
                    icon="close",
                    on_click=_close_bastion,
                ).props(
                    f'size="sm" color="negative" '
                    f'aria-label="Close bastion session on {worker_id}"'
                )
            else:
                ui.button(
                    "Launch Bastion Session",
                    icon="terminal",
                    on_click=_launch_bastion,
                ).props(
                    f'size="sm" color="primary" '
                    f'aria-label="Launch bastion session on {worker_id}"'
                )

    async def _launch_bastion() -> None:
        if pipeline is None or identity is None:
            _render_controls(
                error_msg="Session launcher unavailable in read-only mode."
            )
            return
        is_admin = "admin" in identity.roles
        session_id = f"bastion-{uuid4().hex[:8]}"
        try:
            info = await dispatch_command(
                pipeline,
                CreateBastionSessionCommand(
                    node_id=worker_id,
                    session_id=session_id,
                    user_id=identity.user_id,
                    elevate=is_admin,
                ),
            )
        except Exception as exc:  # noqa: BLE001
            _render_controls(error_msg=str(exc))
            return
        _render_controls(active_info=info)

    _render_controls()
    if auto_launch:
        ui.timer(0.05, _launch_bastion, once=True)


async def open_node_inspection_drawer(
    pulse: NodeTelemetryPulse,
    jobs: list[JobSpec] | None = None,
    *,
    pipeline: ExecutionPipeline | None = None,
    identity: Identity | None = None,
    drawer_state: DrawerUIState | None = None,
    metrics_history: dict[str, list[dict[str, float | str]]] | None = None,
    auto_launch_bastion: bool = False,
) -> None:
    """Open slide-over inspection drawer for a worker node with metrics & Bastion.

    Args:
        pulse: Target worker ``NodeTelemetryPulse`` snapshot.
        jobs: Optional cluster ``JobSpec`` list to list leased active jobs.
        pipeline: Optional CQRS ``ExecutionPipeline`` for Bastion launch dispatch.
        identity: Optional authenticated operator ``Identity``.
        drawer_state: Optional ``DrawerUIState`` hosting the persistent drawer.
        metrics_history: Optional per-worker metrics history dictionary.
        auto_launch_bastion: When ``True``, immediately triggers bastion creation.
    """
    samples = (metrics_history or {}).get(pulse.worker_id, [])
    leased_jobs = [
        j.id
        for j in (jobs or [])
        if j.assigned_worker_id == pulse.worker_id
        and str(j.state) in ("RUNNING", "PROVISIONING", "CLEANUP")
    ]
    cached_hashes = list(getattr(pulse, "cached_collateral_hashes", []) or [])
    host_ctx = (
        drawer_state.host
        if drawer_state is not None and drawer_state.host is not None
        else nullcontext()
    )
    with (
        host_ctx,
        configure_responsive_drawer(ui.dialog()) as drawer,
        ui.card().classes(
            "w-full sm:w-[520px] max-w-[100vw] h-full overflow-y-auto p-4 sm:p-6"
        ),
    ):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label(f"Node: {pulse.worker_id}").classes("text-lg font-bold")
            ui.button(icon="close", on_click=drawer.close).props(
                'flat round dense color="grey-3" aria-label="Close node inspection drawer"'
            )
        render_kv_strip(
            [
                ("CPU", f"{pulse.cpu_utilization_pct:.1f}%"),
                ("RAM", f"{pulse.memory_used_mb} / {pulse.memory_total_mb} MB"),
                ("Load (1m)", f"{pulse.load_average[0]:.2f}"),
            ],
            extra_classes="mt-1",
            label_classes="text-slate-400",
            value_classes="text-slate-200 font-semibold",
            ui_mod=ui,
        )
        ui.label(
            f"Active Leases ({len(leased_jobs)}): "
            f"{', '.join(leased_jobs) if leased_jobs else 'Idle'}"
        ).classes("text-xs font-mono text-slate-300 mt-1")
        hb_str = (
            f"{pulse.heartbeat_ttl_seconds:.1f}s / 60s"
            if pulse.heartbeat_ttl_seconds is not None
            else "Unknown"
        )
        idle_since_str = (
            pulse.idle_since.strftime("%Y-%m-%d %H:%M:%S UTC")
            if pulse.idle_since is not None
            else "N/A"
        )
        pool_ttl_str = (
            f"{pulse.idle_ttl_seconds}s"
            if pulse.idle_ttl_seconds is not None
            else "N/A"
        )
        render_kv_strip(
            [
                ("Scale-Down TTL", pulse.format_scale_down_ttl()),
                ("Heartbeat Expiry", hb_str),
                ("Idle Since", idle_since_str),
                ("Warm-Idle Pool TTL", pool_ttl_str),
            ],
            extra_classes="mt-1",
            label_classes="text-slate-400",
            value_classes="text-slate-300",
            ui_mod=ui,
        )

        ui.label("Recent Metrics Histogram").classes("text-sm font-semibold mt-4")
        cpu_svg = build_node_metrics_histogram_svg(
            samples, metric_key="cpu", label="CPU %", bar_color="#38bdf8"
        )
        ram_svg = build_node_metrics_histogram_svg(
            samples, metric_key="ram_pct", label="RAM %", bar_color="#34d399"
        )
        ui.html(
            f'<div class="flex flex-col gap-2 mt-1">{cpu_svg}{ram_svg}</div>',
            sanitize=False,
        )

        ui.label("Cached Collateral Hashes").classes("text-sm font-semibold mt-4")
        if cached_hashes:
            for digest in cached_hashes[:10]:
                ui.label(str(digest)).classes("text-xs font-mono text-slate-300")
        else:
            ui.label("No cached collateral hashes reported.").classes(
                "text-xs text-slate-400"
            )

        _render_bastion_launcher(
            pipeline,
            identity,
            pulse.worker_id,
            auto_launch=auto_launch_bastion,
        )
    drawer.open()


def scaling_render_key(
    scaling: ClusterScalingSnapshot | None,
) -> tuple[Any, ...] | None:
    """Return a comparison key of structural scaling fields (excluding volatile timers)."""
    if scaling is None:
        return None
    states_map = _pool_states_map(scaling)
    pool_ids = _ordered_pool_ids(scaling)
    pool_state_key = tuple(
        (
            pid,
            states_map[pid].desired_nodes if pid in states_map else 0,
            states_map[pid].current_nodes if pid in states_map else 0,
            states_map[pid].ready_nodes if pid in states_map else 0,
            states_map[pid].max_nodes if pid in states_map else 0,
            states_map[pid].idle_drain_seconds if pid in states_map else 0,
        )
        for pid in pool_ids
    )
    circuit = scaling.pool_circuit or {}
    circuits_key = tuple(
        (
            pid,
            str((scaling.pool_circuits.get(pid) or {}).get("state", "CLOSED")).upper(),
            int((scaling.pool_circuits.get(pid) or {}).get("trip_count") or 0),
            (scaling.pool_circuits.get(pid) or {}).get("reason"),
        )
        for pid in pool_ids
    )
    dec = scaling.last_decision
    return (
        scaling.accepting_jobs,
        scaling.intake_pause_reason,
        scaling.pool_id,
        tuple(pool_ids),
        scaling.scaling_status,
        scaling.csp_lifecycle_state,
        pool_state_key,
        circuits_key,
        scaling.recommended_max_nodes,
        scaling.budget_strategy,
        str(circuit.get("state", "CLOSED")).upper(),
        int(circuit.get("trip_count") or 0),
        circuit.get("reason"),
        dec.action if dec is not None else None,
        dec.reason if dec is not None else None,
        scaling.last_decision_at,
    )


def _scaling_badge_classes(status_label: str) -> str:
    """Return WCAG 2.1 AA high-contrast badge classes for scaling status."""
    upper = status_label.upper()
    if upper in ("DEGRADED", "STALLED", "OPEN"):
        return "bg-red-900 text-red-100 border border-red-700"
    if upper in (
        "SCALING_UP",
        "SCALING",
        "HALF_OPEN",
        "PAUSED",
        "DRAINING",
        "NOT ACCEPTING NEW JOBS",
    ):
        return "bg-amber-900 text-amber-100 border border-amber-700"
    if upper in ("READY", "ACTIVE", "CLOSED", "ACCEPTING JOBS"):
        return "bg-emerald-900 text-emerald-100 border border-emerald-700"
    return "bg-slate-800 text-slate-100 border border-slate-700"


def _render_reconcile_button(
    pipeline: ExecutionPipeline | None,
    identity: Identity | None,
    on_reconciled: Any,
) -> None:
    """Render operator/admin role-gated Reconcile Now button."""
    if pipeline is None or identity is None:
        return
    if not any(r in identity.roles for r in ("admin", "operator")):
        return

    async def _trigger_reconcile() -> None:
        await dispatch_command(
            pipeline,
            ReconcileCapacityCommand(
                user_id=identity.user_id,
                elevate=True,
            ),
        )
        if callable(on_reconciled):
            on_reconciled()

    ui.button(
        "Reconcile Now",
        icon="sync",
        on_click=_trigger_reconcile,
    ).props(
        'dense outline size="sm" color="primary" aria-label="Reconcile burst pool capacity now"'
    )


def _render_intake_toggle_button(
    pipeline: ExecutionPipeline | None,
    identity: Identity | None,
    scaling: ClusterScalingSnapshot,
    on_reconciled: Any,
) -> None:
    """Render operator/admin role-gated cluster intake pause/resume button."""
    if pipeline is None or identity is None:
        return
    if not any(r in identity.roles for r in ("admin", "operator")):
        return

    next_accepting = not scaling.accepting_jobs
    label = "Resume Intake" if next_accepting else "Pause Intake"
    icon = "play_arrow" if next_accepting else "pause"
    color = "positive" if next_accepting else "warning"
    aria = (
        "Resume cluster job intake"
        if next_accepting
        else "Pause cluster job intake for maintenance or local fallback"
    )

    async def _toggle_intake() -> None:
        await dispatch_command(
            pipeline,
            SetClusterIntakeCommand(
                user_id=identity.user_id,
                elevate=True,
                accepting_jobs=next_accepting,
                reason=None if next_accepting else "Paused by operator via Dashboard",
            ),
        )
        if callable(on_reconciled):
            on_reconciled()

    ui.button(
        label,
        icon=icon,
        on_click=_toggle_intake,
    ).props(f'dense outline size="sm" color="{color}" aria-label="{aria}"')


def _render_intake_badge(scaling: ClusterScalingSnapshot) -> None:
    """Render WCAG 2.1 AA intake acceptance status badge."""
    if scaling.accepting_jobs:
        intake_label = "ACCEPTING JOBS"
        badge_key = "ACCEPTING JOBS"
    else:
        intake_label = "NOT ACCEPTING NEW JOBS"
        if scaling.intake_pause_reason:
            intake_label = f"{intake_label} — {scaling.intake_pause_reason}"
        badge_key = "NOT ACCEPTING NEW JOBS"
    ui.label(intake_label).classes(
        f"text-xs font-mono px-2 py-0.5 rounded {_scaling_badge_classes(badge_key)}"
    )


def _split_csv_urls(raw: str) -> list[str]:
    """Split comma-separated Apprise URLs into a stripped list."""
    return [part.strip() for part in raw.split(",") if part.strip()]


def _render_cluster_routing_section(
    pipeline: ExecutionPipeline,
    identity: Identity,
    current: Any,
    can_write: bool,
    dialog: ui.dialog,
) -> None:
    """Render admin/operator cluster-wide Apprise routing controls inside dialog."""
    ui.label("Cluster Notification Settings (Apprise)").classes(
        "text-base font-semibold text-slate-100"
    )
    ro_props = "readonly" if not can_write else ""
    ops_crit_in = (
        ui.input(
            "ops_critical URLs (comma-separated)",
            value=", ".join(current.ops_critical),
        )
        .classes("w-full")
        .props(ro_props)
    )
    ops_info_in = (
        ui.input(
            "ops_info URLs (comma-separated)",
            value=", ".join(current.ops_info),
        )
        .classes("w-full")
        .props(ro_props)
    )
    budget_in = (
        ui.input(
            "budget URLs (comma-separated)",
            value=", ".join(current.budget),
        )
        .classes("w-full")
        .props(ro_props)
    )
    runs_in = (
        ui.input(
            "runs_default URLs (comma-separated)",
            value=", ".join(current.runs_default),
        )
        .classes("w-full")
        .props(ro_props)
    )
    with ui.row().classes("w-full gap-2"):
        run_trig_in = (
            ui.input(
                "Default Run Triggers",
                value=str(current.run_triggers.name or current.run_triggers.value),
            )
            .classes("flex-1")
            .props(ro_props)
        )
        job_trig_in = (
            ui.input(
                "Default Job Triggers",
                value=str(current.job_triggers.name or current.job_triggers.value),
            )
            .classes("flex-1")
            .props(ro_props)
        )
    with ui.row().classes("w-full items-center gap-4"):
        cooldown_in = (
            ui.number(
                "Alert Cooldown (seconds)",
                value=current.cooldown_seconds,
                min=0.0,
            )
            .classes("flex-1")
            .props(ro_props)
        )
        ops_info_sw = ui.switch(
            "Enable ops_info alerts",
            value=current.ops_info_enabled,
        )
        if not can_write:
            ops_info_sw.disable()

    async def _save() -> None:
        await dispatch_command(
            pipeline,
            UpdateNotificationSettingsCommand(
                user_id=identity.user_id,
                elevate=True,
                ops_critical=_split_csv_urls(str(ops_crit_in.value or "")),
                ops_info=_split_csv_urls(str(ops_info_in.value or "")),
                budget=_split_csv_urls(str(budget_in.value or "")),
                runs_default=_split_csv_urls(str(runs_in.value or "")),
                cooldown_seconds=float(cooldown_in.value or 0.0),
                run_triggers=NotificationTrigger.parse(
                    str(run_trig_in.value or "ERRORS")
                ),
                job_triggers=NotificationTrigger.parse(
                    str(job_trig_in.value or "NONE")
                ),
                ops_info_enabled=bool(ops_info_sw.value),
            ),
        )
        ui.notify("Notification settings updated", type="positive")
        dialog.close()

    async def _test_alert() -> None:
        res = await dispatch_command(
            pipeline,
            SendTestNotificationCommand(
                user_id=identity.user_id,
                elevate=True,
                category=NotificationAlertCategory.OPS_CRITICAL,
            ),
        )
        ok = bool(isinstance(res, dict) and res.get("delivered"))
        ui.notify(
            "Test alert delivered"
            if ok
            else "No targets configured or delivery failed",
            type="positive" if ok else "warning",
        )

    if can_write:
        with ui.row().classes("w-full justify-end gap-2 mt-2"):
            ui.button(
                "Send Test Alert",
                icon="notifications_active",
                on_click=_test_alert,
            ).props(
                'dense outline size="sm" color="secondary" aria-label="Send test notification"'
            )
            ui.button("Save Routing", icon="save", on_click=_save).props(
                'dense size="sm" color="primary" aria-label="Save notification settings"'
            )


def _render_personal_prefs_section(
    pipeline: ExecutionPipeline,
    identity: Identity,
    prefs: Any,
    can_scope_all: bool,
    dialog: ui.dialog,
) -> None:
    """Render per-user notification filter controls inside dialog."""
    ui.label("Personal Notification Filters").classes(
        "text-base font-semibold text-slate-100 mt-2"
    )
    enabled_sw = ui.switch("Enable personal alerts", value=bool(prefs.enabled))
    targets_in = ui.input(
        "Personal Apprise URLs (comma-separated)",
        value=", ".join(prefs.targets),
    ).classes("w-full")
    with ui.row().classes("w-full gap-2"):
        run_trig_in = ui.input(
            "Run Triggers (e.g. TERMINAL, ERRORS, NONE)",
            value=str(prefs.run_triggers.name or prefs.run_triggers.value),
        ).classes("flex-1")
        job_trig_in = ui.input(
            "Job Triggers (e.g. FAILED,PREEMPTED, NONE)",
            value=str(prefs.job_triggers.name or prefs.job_triggers.value),
        ).classes("flex-1")
    scope_options = [
        NotificationOwnershipScope.MINE.value,
        NotificationOwnershipScope.PROJECT.value,
    ]
    if can_scope_all:
        scope_options.append(NotificationOwnershipScope.ALL.value)
    with ui.row().classes("w-full gap-2"):
        scope_sel = ui.select(
            scope_options,
            value=prefs.ownership_scope.value
            if prefs.ownership_scope.value in scope_options
            else NotificationOwnershipScope.MINE.value,
            label="Ownership Scope",
        ).classes("flex-1")
        owners_in = ui.input(
            "Follow Owner IDs (comma-separated)",
            value=", ".join(prefs.owner_ids),
        ).classes("flex-1")
    projects_in = ui.input(
        "Project IDs (for 'project' scope, comma-separated)",
        value=", ".join(prefs.project_ids),
    ).classes("w-full")

    async def _save_prefs() -> None:
        await dispatch_command(
            pipeline,
            UpdateUserNotificationPreferencesCommand(
                user_id=identity.user_id,
                elevate=can_scope_all,
                enabled=bool(enabled_sw.value),
                targets=_split_csv_urls(str(targets_in.value or "")),
                run_triggers=NotificationTrigger.parse(
                    str(run_trig_in.value or "TERMINAL")
                ),
                job_triggers=NotificationTrigger.parse(
                    str(job_trig_in.value or "NONE")
                ),
                ownership_scope=NotificationOwnershipScope(str(scope_sel.value)),
                project_ids=_split_csv_urls(str(projects_in.value or "")),
                owner_ids=_split_csv_urls(str(owners_in.value or "")),
            ),
        )
        ui.notify("Personal notification preferences saved", type="positive")
        dialog.close()

    with ui.row().classes("w-full justify-end gap-2 mt-2"):
        ui.button("Save Preferences", icon="tune", on_click=_save_prefs).props(
            'dense size="sm" color="primary" aria-label="Save personal notification preferences"'
        )


def _render_notifications_button(
    pipeline: ExecutionPipeline | None,
    identity: Identity | None,
) -> None:
    """Render RBAC-gated Notifications settings drawer trigger (cluster + personal)."""
    if pipeline is None or identity is None:
        return
    can_read_cluster = any(
        r in identity.roles for r in ("admin", "operator", "auditor")
    )
    can_write_cluster = "admin" in identity.roles
    can_scope_all = any(r in identity.roles for r in ("admin", "operator"))

    async def _open_notifications_dialog() -> None:
        current = (
            await dispatch_query(
                pipeline,
                GetNotificationSettingsQuery(user_id=identity.user_id, elevate=True),
            )
            if can_read_cluster
            else None
        )
        prefs = await dispatch_query(
            pipeline,
            GetUserNotificationPreferencesQuery(
                user_id=identity.user_id, elevate=can_scope_all
            ),
        )
        with (
            ui.dialog() as dialog,
            ui.card().classes(
                "w-full sm:w-[560px] max-w-[100vw] p-4 sm:p-5 bg-slate-900 border border-slate-700"
            ),
        ):
            if current is not None:
                _render_cluster_routing_section(
                    pipeline, identity, current, can_write_cluster, dialog
                )
                ui.separator().classes("my-3 bg-slate-700")
            _render_personal_prefs_section(
                pipeline, identity, prefs, can_scope_all, dialog
            )
            with ui.row().classes("w-full justify-end mt-2"):
                ui.button("Close", on_click=dialog.close).props('dense flat size="sm"')
        dialog.open()

    ui.button(
        "Notifications",
        icon="notifications",
        on_click=_open_notifications_dialog,
    ).props(
        'dense outline size="sm" color="secondary" aria-label="Configure cluster notifications"'
    )


def render_burst_pool_status_bar(
    scaling: ClusterScalingSnapshot | None,
    *,
    pipeline: ExecutionPipeline | None = None,
    identity: Identity | None = None,
    on_reconciled: Any = None,
    node_table_ref: dict[str, Any] | None = None,
) -> None:
    """Render Burst Pool & Autoscaler status bar and priority-ordered multi-pool table.

    Args:
        scaling: Cached ClusterScalingSnapshot, or None if unavailable.
        pipeline: Optional ExecutionPipeline for triggering ReconcileCapacityCommand.
        identity: Optional authenticated Identity for operator/admin role-gating.
        on_reconciled: Optional callback invoked after manual reconciliation succeeds.
        node_table_ref: Optional mutable dict storing live ``ui.table`` handles for
            flicker-free in-place updates.
    """
    if scaling is None:
        return
    has_pool = bool(
        scaling.pool_id
        or scaling.pool_ids
        or scaling.pool_state is not None
        or scaling.pool_states
        or scaling.scaling_status != "IDLE"
    )
    if not has_pool and scaling.accepting_jobs:
        return

    states_map = _pool_states_map(scaling)
    pool_rows = build_burst_pool_rows(scaling)
    desired = _total_desired_nodes(scaling)
    current = _total_current_nodes(scaling)
    ready = _total_ready_nodes(scaling)
    max_ceiling = max(
        (int(ps.max_nodes) for ps in states_map.values()),
        default=None,
    )
    budget_cap = (
        scaling.recommended_max_nodes
        if scaling.recommended_max_nodes is not None
        else (max_ceiling if max_ceiling is not None else "—")
    )
    csp_state = scaling.csp_lifecycle_state or "IDLE"
    circuit = scaling.pool_circuit or {}
    circuit_state = str(circuit.get("state", "CLOSED")).upper()
    retry_after = float(circuit.get("retry_after_seconds") or 0.0)
    trip_count = int(circuit.get("trip_count") or 0)
    trip_reason = circuit.get("reason")
    pool_heading = (
        f"Burst Pools ({len(pool_rows)} configured)"
        if len(pool_rows) > 1
        else f"Burst Pool: {scaling.pool_id or 'default'}"
    )

    with ui.card().classes("w-full bg-slate-900 border border-slate-700 p-3 mt-2"):
        with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
            ui.label(pool_heading).classes("text-sm font-semibold text-slate-100")

            with action_group_row(ui_mod=ui):
                _render_notifications_button(pipeline, identity)
                _render_intake_toggle_button(pipeline, identity, scaling, on_reconciled)
                _render_reconcile_button(pipeline, identity, on_reconciled)

        with ui.row().classes("w-full items-center flex-wrap gap-1.5 mt-1.5"):
            status_text = scaling.scaling_status.replace("_", " ")
            if scaling.scale_up_elapsed_seconds is not None:
                status_text = (
                    f"{status_text} ({scaling.scale_up_elapsed_seconds:.0f}s / "
                    f"{scaling.scale_up_grace_seconds:.0f}s)"
                )
            ui.label(status_text).classes(
                f"text-xs font-mono px-2 py-0.5 rounded {_scaling_badge_classes(scaling.scaling_status)}"
            )
            circuit_label = f"Circuit: {circuit_state}"
            if circuit_state == "OPEN" and retry_after > 0:
                circuit_label = f"{circuit_label} (retry {retry_after:.0f}s)"
            if trip_count > 0:
                circuit_label = f"{circuit_label} · trips={trip_count}"
            ui.label(circuit_label).classes(
                f"text-xs font-mono px-2 py-0.5 rounded {_scaling_badge_classes(circuit_state)}"
            )
            _render_intake_badge(scaling)

        render_kv_strip(
            [
                ("Desired", desired),
                ("Provisioned", current),
                ("Ready", ready),
                ("Budget Cap", budget_cap),
                ("CSP State", csp_state),
                ("Strategy", scaling.budget_strategy or "default"),
            ],
            extra_classes="mt-1",
            label_classes="text-slate-400",
            value_classes="text-slate-200 font-semibold",
            ui_mod=ui,
        )
        if trip_reason:
            ui.label(f"Circuit Reason: {trip_reason}").classes(
                "text-xs text-red-200 mt-0.5"
            )
        if scaling.last_decision is not None:
            dec = scaling.last_decision
            ts_str = (
                scaling.last_decision_at.strftime("%H:%M:%S UTC")
                if scaling.last_decision_at is not None
                else ""
            )
            ui.label(
                f"Last Autoscaler Decision ({ts_str}): {dec.action} — {dec.reason}"
            ).classes("text-xs text-slate-300 mt-0.5")
        if pool_rows:
            pool_card_slot = build_mobile_card_slot(
                title_expr="props.row.pool_label",
                subtitle_expr="'Priority #' + props.row.priority",
                exclude_fields=("pool_label", "priority"),
            )
            pool_table = create_responsive_table(
                columns=BURST_POOL_COLUMNS,
                rows=pool_rows,
                row_key="pool_id",
                secondary_columns=("desired", "current", "idle_ttl", "last_decision"),
                props="dense flat",
                mobile_card_slot=pool_card_slot,
                ui_mod=ui,
            )
            if node_table_ref is not None:
                node_table_ref["pool_table"] = pool_table


def render_nodes_section(
    nodes: list[NodeTelemetryPulse],
    jobs: list[JobSpec] | None = None,
    *,
    pipeline: ExecutionPipeline | None = None,
    identity: Identity | None = None,
    drawer_state: DrawerUIState | None = None,
    metrics_history: dict[str, list[dict[str, float | str]]] | None = None,
    node_table_ref: dict[str, Any] | None = None,
    scaling: ClusterScalingSnapshot | None = None,
    on_reconciled: Any = None,
) -> None:
    """Render Active Nodes telemetry table and diagrams-generated topology SVG.

    Args:
        nodes: Active worker NodeTelemetryPulse list.
        jobs: Optional JobSpec list for worker job annotations.
        pipeline: Optional CQRS ``ExecutionPipeline`` for Bastion session launch.
        identity: Optional authenticated operator ``Identity``.
        drawer_state: Optional ``DrawerUIState`` for persistent drawer hosting.
        metrics_history: Optional per-worker metrics history dictionary.
        node_table_ref: Optional mutable dict storing live ``ui.table`` handle for
            flicker-free in-place heartbeat updates.
        scaling: Optional ClusterScalingSnapshot for burst-pool status & topology.
        on_reconciled: Optional callback invoked after manual Reconcile Now action.
    """
    if metrics_history is not None:
        record_node_metrics_samples(metrics_history, nodes)

    ui.label("Active Nodes & Cluster Topology").classes("text-lg font-semibold mt-4")
    render_burst_pool_status_bar(
        scaling,
        pipeline=pipeline,
        identity=identity,
        on_reconciled=on_reconciled,
        node_table_ref=node_table_ref,
    )
    rows = build_node_rows(nodes, jobs, scaling=scaling)
    if not rows:
        if node_table_ref is not None:
            node_table_ref.clear()
        ui.label("No active worker nodes reporting telemetry.").classes(
            "text-slate-300 text-sm"
        )
    else:
        nodes_by_id = {n.worker_id: n for n in nodes}
        node_actions_html = """
                <div v-if="!props.row.is_ghost" class="row justify-end q-gutter-xs no-wrap">
                    <q-btn
                        dense flat round size="sm" icon="visibility" color="primary"
                        :aria-label="'Inspect node ' + props.row.worker_id"
                        @click.stop="$parent.$emit('inspect_node', props.row)"
                    >
                        <q-tooltip>Inspect node metrics &amp; cached collateral</q-tooltip>
                    </q-btn>
                    <q-btn
                        dense flat round size="sm" icon="terminal" color="purple-8"
                        :aria-label="'Launch bastion session on ' + props.row.worker_id"
                        @click.stop="$parent.$emit('launch_bastion', props.row)"
                    >
                        <q-tooltip>Launch Bastion SSH session</q-tooltip>
                    </q-btn>
                </div>
                <span v-else class="text-xs text-amber-200 font-mono">PROVISIONING</span>
        """
        node_card_slot = build_mobile_card_slot(
            title_expr="props.row.worker_id",
            actions_html=node_actions_html,
            exclude_fields=("worker_id", "actions"),
        )
        table = create_responsive_table(
            columns=NODE_TABLE_COLUMNS,
            rows=rows,
            row_key="worker_id",
            secondary_columns=("load_1m", "last_seen", "ttl"),
            pagination={"rowsPerPage": 10, "sortBy": "worker_id", "descending": False},
            mobile_card_slot=node_card_slot,
            ui_mod=ui,
        )
        if node_table_ref is not None:
            node_table_ref["table"] = table
            node_table_ref["workers"] = tuple(sorted(nodes_by_id))
            node_table_ref["nodes_by_id"] = nodes_by_id
            node_table_ref["jobs"] = jobs
            node_table_ref["scaling"] = scaling
            node_table_ref["scaling_key"] = scaling_render_key(scaling)
        table.add_slot(
            "body-cell-ttl",
            """
            <q-td :props="props">
                <span>{{ props.row.ttl }}</span>
                <q-tooltip v-if="props.row.ttl_tooltip">{{ props.row.ttl_tooltip }}</q-tooltip>
            </q-td>
            """,
        )
        table.add_slot(
            "body-cell-actions",
            f"""
            <q-td :props="props">
                {node_actions_html}
            </q-td>
            """,
        )

        async def _open_node_from_row(
            worker_id: str, *, auto_bastion: bool = False
        ) -> None:
            current_nodes = (
                node_table_ref.get("nodes_by_id", nodes_by_id)
                if node_table_ref is not None
                else nodes_by_id
            )
            current_jobs = (
                node_table_ref.get("jobs", jobs) if node_table_ref is not None else jobs
            )
            pulse = current_nodes.get(worker_id)
            if pulse is not None:
                await open_node_inspection_drawer(
                    pulse,
                    current_jobs,
                    pipeline=pipeline,
                    identity=identity,
                    drawer_state=drawer_state,
                    metrics_history=metrics_history,
                    auto_launch_bastion=auto_bastion,
                )

        async def _on_inspect_node(ev: object) -> None:
            args = getattr(ev, "args", {}) or {}
            await _open_node_from_row(str(args.get("worker_id", "")))

        async def _on_row_click(ev: object) -> None:
            args = getattr(ev, "args", None)
            if isinstance(args, list) and len(args) >= 2 and isinstance(args[1], dict):
                await _open_node_from_row(str(args[1].get("worker_id", "")))

        async def _on_launch_bastion(ev: object) -> None:
            args = getattr(ev, "args", {}) or {}
            await _open_node_from_row(str(args.get("worker_id", "")), auto_bastion=True)

        table.on("inspect_node", _on_inspect_node)
        table.on("rowClick", _on_row_click)
        table.on("launch_bastion", _on_launch_bastion)

    ui.label("Cluster Topology").classes("text-md font-semibold mt-4")
    svg_markup = generate_cluster_topology_svg(nodes, jobs, scaling=scaling)
    topo_html = ui.html(
        '<div role="img" tabindex="0" aria-label="Hexaqueue cluster topology diagram" '
        'class="w-full overflow-x-auto bg-white rounded p-3 mt-1">'
        f"{svg_markup}"
        "</div>",
        sanitize=False,
    )
    if topo_html is not None and hasattr(topo_html, "classes"):
        topo_html.classes("w-full max-w-full")
    _render_live_node_metrics(nodes, metrics_history)
    _render_infra_logs_panel(pipeline=pipeline, identity=identity)


def _format_infra_logs_plain_text(result: InfraLogQueryResult) -> str:
    """Format InfraLogQueryResult entries as safe plain-text lines."""
    if not result.enabled:
        return result.status_message or "Infrastructure log search is disabled."
    if not result.entries:
        return f"No infrastructure log entries found ({result.provider})."
    lines: list[str] = []
    for entry in result.entries:
        ts = entry.timestamp.isoformat()
        target = entry.node_id or entry.ip_address or "-"
        lvl = entry.level or "-"
        lines.append(f"{ts} [{entry.source.value}] {target} {lvl}: {entry.message}")
    return "\n".join(lines)


def _render_infra_logs_panel(
    *,
    pipeline: ExecutionPipeline | Any | None,
    identity: Identity | None,
) -> None:
    """Render a read-only Infrastructure Logs expansion panel on Active Nodes."""
    if pipeline is None or not hasattr(pipeline, "get_infra_logs"):
        return
    roles = getattr(identity, "roles", ()) if identity is not None else ()
    role_names = {str(r).lower() for r in roles}
    if identity is not None and not (role_names & {"admin", "operator", "auditor"}):
        return

    with (
        ui.expansion(
            "Infrastructure Logs (Worker Journal & Subnet Flow Logs)",
            icon="article",
        ).classes("w-full mt-4 bg-slate-900 border border-slate-800 rounded"),
        ui.row().classes("w-full items-end gap-3 flex-wrap p-2"),
    ):
        source_select = ui.select(
            options={
                "all": "All Sources",
                "worker_journal": "Worker Journal",
                "flow_log": "Subnet Flow Logs",
            },
            value="all",
            label="Source",
        ).classes("min-w-44")
        node_input = ui.input(
            label="Node ID / Hostname",
            placeholder="e.g. worker-a1-1",
        ).classes("min-w-44")
        text_input = ui.input(
            label="Filter text",
            placeholder="keyword",
        ).classes("min-w-44")
        log_output = ui.code(
            "Click 'Load Infra Logs' to query post-termination worker and flow logs.",
            language="text",
        ).classes("w-full mt-2 max-h-96 overflow-auto")

        async def _load_logs() -> None:
            source_val = InfraLogSource(str(source_select.value or "all"))
            node_val = str(node_input.value or "").strip() or None
            text_val = str(text_input.value or "").strip() or None
            controller: Any = pipeline
            try:
                result = await controller.get_infra_logs(
                    source=source_val,
                    node_id=node_val,
                    text=text_val,
                    limit=100,
                )
                log_output.content = _format_infra_logs_plain_text(result)
            except Exception as exc:
                log_output.content = f"Failed to query infrastructure logs: {exc}"

        ui.button(
            "Load Infra Logs",
            icon="refresh",
            on_click=_load_logs,
        ).props("color=primary")


def _render_live_node_metrics(
    nodes: list[NodeTelemetryPulse],
    metrics_history: dict[str, list[dict[str, float | str]]] | None,
) -> None:
    """Render inline live CPU & RAM metric histograms for active worker nodes."""
    if not nodes or metrics_history is None:
        return
    ui.label("Live Node Metrics").classes("text-md font-semibold mt-4")
    with ui.row().classes("w-full gap-3 flex-wrap mt-1"):
        for pulse in nodes:
            samples = metrics_history.get(pulse.worker_id, [])
            if not samples:
                continue
            cpu_svg = build_node_metrics_histogram_svg(
                samples, metric_key="cpu", label="CPU %", bar_color="#38bdf8"
            )
            ram_svg = build_node_metrics_histogram_svg(
                samples, metric_key="ram_pct", label="RAM %", bar_color="#34d399"
            )
            with ui.card().classes("bg-slate-900 border border-slate-800 p-3"):
                ui.label(pulse.worker_id).classes(
                    "text-xs font-mono font-semibold text-slate-200"
                )
                render_kv_strip(
                    [
                        ("CPU", f"{pulse.cpu_utilization_pct:.1f}%"),
                        ("RAM", f"{pulse.memory_used_mb}/{pulse.memory_total_mb} MB"),
                        ("Load", f"{pulse.load_average[0]:.2f}"),
                    ],
                    extra_classes="mt-0.5",
                    label_classes="text-slate-400",
                    value_classes="text-slate-200",
                    ui_mod=ui,
                )
                with ui.row().classes("items-center flex-wrap gap-2 mt-2"):
                    ui.html(cpu_svg, sanitize=False)
                    ui.html(ram_svg, sanitize=False)


__all__ = [
    "build_burst_pool_rows",
    "build_node_metrics_histogram_svg",
    "build_node_rows",
    "BURST_POOL_COLUMNS",
    "generate_cluster_topology_svg",
    "NODE_TABLE_COLUMNS",
    "open_node_inspection_drawer",
    "record_node_metrics_samples",
    "render_burst_pool_status_bar",
    "render_nodes_section",
    "scaling_render_key",
]
