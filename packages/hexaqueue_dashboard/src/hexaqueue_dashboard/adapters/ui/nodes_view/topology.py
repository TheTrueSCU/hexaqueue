"""Cluster topology SVG and node metrics histogram rendering."""

from __future__ import annotations

import html
import tempfile
from pathlib import Path
from typing import Any

from diagrams import Cluster, Diagram, Edge
from hexastack_core.adapters.logging import get_logger

from hexaqueue_core.adapters.topology import (
    annotate_svg_accessibility,
    get_csp_icon,
    known_providers,
)
from hexaqueue_core.adapters.topology import (
    inline_svg_images as _inline_svg_images,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_core.domain.topology import PROVIDER_LABELS as _PROVIDER_LABELS
from hexaqueue_dashboard.adapters.ui.nodes_view.manifest import (
    build_cluster_topology_manifest,
)
from hexaqueue_dashboard.adapters.ui.nodes_view.rows import (
    _is_baseline_worker,
    _total_desired_nodes,
)
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse

_logger = get_logger(__name__)
_TOPOLOGY_SVG_CACHE: dict[tuple[str, ...], str] = {}
_KNOWN_PROVIDERS: frozenset[str] = known_providers()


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


def _classify_local_tier(pulse: NodeTelemetryPulse) -> str | None:
    """Return 'PERSONAL', 'TEAM', or 'SHARED' for local workstation nodes, else None."""
    labels = getattr(pulse, "labels", None) or {}
    if not isinstance(labels, dict):
        labels = {}
    is_workstation = str(labels.get("workstation", "")).lower() == "true"
    raw_tier = str(
        getattr(pulse, "trust_tier", "") or labels.get("trust_tier", "") or ""
    ).upper()
    pool = str(labels.get("pool", "")).lower()

    if raw_tier in ("PERSONAL", "TEAM") or pool in ("personal", "team"):
        return raw_tier if raw_tier in ("PERSONAL", "TEAM") else pool.upper()
    if is_workstation:
        return raw_tier if raw_tier in ("PERSONAL", "TEAM", "SHARED") else "PERSONAL"
    return None


def _resolve_node_provider(pulse: NodeTelemetryPulse) -> str:
    """Resolve normalized provider key (``oci``, ``gcp``, ``aws``, ``azure``, ``local``).

    Args:
        pulse: Worker node telemetry pulse carrying optional provider/labels metadata.

    Returns:
        Lowercase provider key matching ``_PROVIDER_COMPUTE_ICONS``.

    Notes/Architectural Intent:
        Classifies workstation nodes joined via ``hq node join`` as ``local`` so
        they render with on-prem workstation iconography inside a dedicated
        bounding box rather than inheriting OCI VM icons.
    """
    if _classify_local_tier(pulse) is not None:
        return "local"
    labels = getattr(pulse, "labels", None) or {}
    if not isinstance(labels, dict):
        labels = {}
    raw = (
        str(
            getattr(pulse, "provider", "")
            or labels.get("provider", "")
            or labels.get("csp", "")
            or ""
        )
        .strip()
        .lower()
    )
    if raw in ("onprem", "on_prem", "workstation", "local"):
        return "local"
    if raw in _KNOWN_PROVIDERS:
        return raw
    return "oci"


def _append_fallback_local_tiers(
    sections: list[str],
    local_groups: dict[str, list[str]],
    y_cursor: int,
) -> int:
    """Append local PERSONAL/TEAM/SHARED tier boxes to fallback SVG sections."""
    if not any(local_groups.values()):
        return y_cursor
    y_cursor += 8
    sections.append(
        f'<text x="535" y="{y_cursor + 12}" text-anchor="middle" fill="#475569" '
        f'font-size="11" font-weight="600">{_PROVIDER_LABELS["local"]}</text>'
    )
    y_cursor += 18
    tier_colors = {
        "PERSONAL": ("#6d28d9", "#5b21b6"),
        "TEAM": ("#0f766e", "#115e59"),
        "SHARED": ("#475569", "#334155"),
    }
    for tier_name, tier_ids in local_groups.items():
        if not tier_ids:
            continue
        hdr_fill, row_fill = tier_colors[tier_name]
        y_cursor += 8
        sections.append(
            f'<rect x="450" y="{y_cursor}" width="170" height="28" rx="6" fill="{hdr_fill}"/>'
            f'<text x="535" y="{y_cursor + 19}" text-anchor="middle" fill="#ffffff" '
            f'font-size="11">Local {tier_name.title()} ({len(tier_ids)})</text>'
        )
        y_cursor += 34
        for wid in tier_ids:
            sections.append(
                f'<text x="444" y="{y_cursor + 16}" text-anchor="end" '
                'fill="#64748b" font-size="9">Tailscale</text>'
                f'<rect x="450" y="{y_cursor}" width="170" height="24" rx="4" '
                f'fill="{row_fill}"/>'
                f'<text x="535" y="{y_cursor + 16}" text-anchor="middle" '
                f'fill="#ffffff" font-size="11">{html.escape(wid)}</text>'
            )
            y_cursor += 30
    return y_cursor


def _partition_topology_nodes(
    nodes: list[NodeTelemetryPulse],
) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """Split node IDs into baseline, cloud burst pool, and local tier groups."""
    local_groups: dict[str, list[str]] = {"PERSONAL": [], "TEAM": [], "SHARED": []}
    baseline_ids: list[str] = []
    pool_ids: list[str] = []
    for pulse in nodes:
        local_tier = _classify_local_tier(pulse)
        if local_tier is not None:
            local_groups[local_tier].append(pulse.worker_id)
        elif _is_baseline_worker(pulse.worker_id):
            baseline_ids.append(pulse.worker_id)
        else:
            pool_ids.append(pulse.worker_id)
    baseline_ids.sort()
    pool_ids.sort()
    for group in local_groups.values():
        group.sort()
    return baseline_ids, pool_ids, local_groups


def _append_fallback_other_clouds(
    sections: list[str],
    desired_by_provider: dict[str, int],
    y_cursor: int,
    *,
    scaling: ClusterScalingSnapshot | None = None,
) -> int:
    """Append non-OCI CSP provisioning sections to the fallback SVG."""
    for prov_key in sorted(
        k for k, v in desired_by_provider.items() if k != "oci" and v > 0
    ):
        desired_for_prov = desired_by_provider[prov_key]
        box_label = _PROVIDER_LABELS.get(prov_key, prov_key.upper())
        header_label = f"{box_label} (0/{desired_for_prov})"
        sections.append(
            f'<rect x="450" y="{y_cursor}" width="170" height="28" rx="6" fill="#0f766e"/>'
            f'<text x="535" y="{y_cursor + 19}" text-anchor="middle" fill="#ffffff" '
            f'font-size="11">{html.escape(header_label)}</text>'
        )
        y_cursor += 34
        for idx in range(desired_for_prov):
            suffix = (
                " [STALLED]"
                if scaling is not None and scaling.scaling_status == "STALLED"
                else " [PROVISIONING]"
            )
            label = f"{prov_key}-provisioning-{idx + 1}{suffix}"
            sections.append(
                f'<text x="444" y="{y_cursor + 16}" text-anchor="end" '
                'fill="#64748b" font-size="9">Tailscale mesh</text>'
                f'<rect x="450" y="{y_cursor}" width="170" height="24" rx="4" '
                'fill="#1e293b" stroke="#f59e0b" stroke-dasharray="4 3"/>'
                f'<text x="535" y="{y_cursor + 16}" text-anchor="middle" '
                f'fill="#fef3c7" font-size="10">{html.escape(label)}</text>'
            )
            y_cursor += 30
        y_cursor += 8
    return y_cursor


def _fallback_topology_svg(
    nodes: list[NodeTelemetryPulse],
    scaling: ClusterScalingSnapshot | None = None,
) -> str:
    """Return an accessible fallback SVG when Graphviz `dot` is unavailable."""
    baseline_ids, pool_ids, local_groups = _partition_topology_nodes(nodes)
    has_pool, _pool_state, _total_desired, circuit_state = _topology_scaling_parts(
        scaling
    )
    desired_by_provider = _desired_nodes_by_provider(scaling)
    desired_nodes = desired_by_provider.get("oci", 0)
    has_oci_pool = bool(
        pool_ids
        or "oci" in desired_by_provider
        or (has_pool and not desired_by_provider)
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
    if pool_ids or has_oci_pool:
        circuit_tag = (
            f" [CIRCUIT {circuit_state}]"
            if circuit_state in ("OPEN", "HALF_OPEN")
            else ""
        )
        header_fill = "#b91c1c" if circuit_state == "OPEN" else "#15803d"
        header_label = (
            f"Burst Worker Pool ({len(pool_ids)}/{desired_nodes}){circuit_tag}"
            if has_pool and has_oci_pool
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
        if not pool_ids and missing_count == 0 and has_oci_pool:
            sections.append(
                f'<rect x="450" y="{y_cursor}" width="170" height="24" rx="4" '
                'fill="#1e293b" stroke="#64748b" stroke-dasharray="4 3"/>'
                f'<text x="535" y="{y_cursor + 16}" text-anchor="middle" '
                'fill="#e2e8f0" font-size="11">Scale-to-zero (0 nodes)</text>'
            )
            y_cursor += 30
    y_cursor = _append_fallback_other_clouds(
        sections, desired_by_provider, y_cursor, scaling=scaling
    )
    y_cursor = _append_fallback_local_tiers(sections, local_groups, y_cursor)
    height = max(160, y_cursor + 16)
    worker_section = "".join(sections)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 {height}" '
        'aria-hidden="true" '
        'style="width:100%;max-width:640px;height:auto;">'
        f'<rect width="640" height="{height}" fill="#ffffff" rx="8"/>'
        f'<text x="210" y="15" text-anchor="middle" fill="#475569" '
        f'font-size="11" font-weight="600">{_PROVIDER_LABELS["oci"]}</text>'
        '<rect x="20" y="50" width="160" height="60" rx="6" fill="#1d4ed8"/>'
        '<text x="100" y="85" text-anchor="middle" fill="#ffffff" font-size="13">'
        "Controller</text>"
        '<text x="210" y="50" text-anchor="middle" fill="#475569" font-size="9">'
        "mTLS / ADB</text>"
        '<rect x="240" y="20" width="160" height="50" rx="6" fill="#0f766e"/>'
        '<text x="320" y="50" text-anchor="middle" fill="#ffffff" font-size="13">'
        "Oracle ADB</text>"
        '<text x="210" y="108" text-anchor="middle" fill="#475569" font-size="9">'
        "presigned URL</text>"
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
            provider = _resolve_node_provider(pulse)
            (
                controller
                >> Edge(label="private VCN")
                >> get_csp_icon(provider, "compute")(pulse.worker_id)
            )
        missing_count = max(0, desired_nodes - len(pool_nodes))
        for idx in range(missing_count):
            suffix = (
                " [STALLED]"
                if scaling is not None and scaling.scaling_status == "STALLED"
                else " [PROVISIONING]"
            )
            (
                controller
                >> Edge(label="private VCN", style="dashed")
                >> get_csp_icon("oci", "compute")(f"provisioning-{idx + 1}{suffix}")
            )
        if not pool_nodes and missing_count == 0 and has_pool:
            (
                controller
                >> Edge(label="private VCN", style="dashed")
                >> get_csp_icon("oci", "compute")("Scale-to-zero\n(0 nodes)")
            )


def _group_topology_nodes(
    nodes: list[NodeTelemetryPulse],
) -> tuple[
    list[NodeTelemetryPulse],
    list[NodeTelemetryPulse],
    dict[str, list[NodeTelemetryPulse]],
    dict[str, list[NodeTelemetryPulse]],
]:
    """Group telemetry nodes into baseline, OCI pool, other-CSP pools, and local tiers."""
    local_by_tier: dict[str, list[NodeTelemetryPulse]] = {
        "PERSONAL": [],
        "TEAM": [],
        "SHARED": [],
    }
    baseline_nodes: list[NodeTelemetryPulse] = []
    oci_pool_nodes: list[NodeTelemetryPulse] = []
    other_cloud_pools: dict[str, list[NodeTelemetryPulse]] = {}
    for pulse in nodes:
        local_tier = _classify_local_tier(pulse)
        if local_tier is not None:
            local_by_tier[local_tier].append(pulse)
        elif _is_baseline_worker(pulse.worker_id):
            baseline_nodes.append(pulse)
        else:
            provider = _resolve_node_provider(pulse)
            if provider == "oci":
                oci_pool_nodes.append(pulse)
            else:
                other_cloud_pools.setdefault(provider, []).append(pulse)
    baseline_nodes.sort(key=lambda n: n.worker_id)
    oci_pool_nodes.sort(key=lambda n: n.worker_id)
    return baseline_nodes, oci_pool_nodes, other_cloud_pools, local_by_tier


def _desired_nodes_by_provider(
    scaling: ClusterScalingSnapshot | None,
) -> dict[str, int]:
    """Return desired burst-node counts keyed by normalized provider name."""
    if scaling is None:
        return {}
    counts: dict[str, int] = {}
    if scaling.pool_states:
        for state in scaling.pool_states.values():
            prov = str(state.provider.value).casefold()
            counts[prov] = counts.get(prov, 0) + max(0, int(state.desired_nodes))
        return counts
    if scaling.pool_state is not None:
        prov = str(scaling.pool_state.provider.value).casefold()
        counts[prov] = max(0, int(scaling.pool_state.desired_nodes))
        return counts
    return {}


def _render_other_cloud_and_local(
    controller: Any,
    other_cloud_pools: dict[str, list[NodeTelemetryPulse]],
    local_by_tier: dict[str, list[NodeTelemetryPulse]],
    *,
    cas: Any | None = None,
    desired_by_provider: dict[str, int] | None = None,
    scaling: ClusterScalingSnapshot | None = None,
) -> None:
    """Render non-OCI CSP bounding boxes and the Local Workstations cluster."""
    desired_map = desired_by_provider or {}
    prov_keys = sorted(
        set(other_cloud_pools)
        | {k for k, v in desired_map.items() if k != "oci" and v > 0}
    )
    for prov_key in prov_keys:
        prov_nodes = sorted(
            other_cloud_pools.get(prov_key, []), key=lambda n: n.worker_id
        )
        desired_for_prov = desired_map.get(prov_key, 0)
        missing_count = max(0, desired_for_prov - len(prov_nodes))
        icon_cls = get_csp_icon(prov_key, "compute")
        box_label = _PROVIDER_LABELS.get(prov_key, prov_key.upper())
        cluster_label = (
            f"{box_label} ({len(prov_nodes)}/{desired_for_prov})"
            if desired_for_prov > 0
            else f"{box_label} ({len(prov_nodes)})"
        )
        with Cluster(cluster_label):
            for pulse in prov_nodes:
                worker_node = icon_cls(pulse.worker_id)
                controller >> Edge(label="Tailscale mesh") >> worker_node
                if cas is not None:
                    (
                        worker_node
                        >> Edge(label="HTTPS PAR (presigned URL)", style="dashed")
                        >> cas
                    )
            for idx in range(missing_count):
                suffix = (
                    " [STALLED]"
                    if scaling is not None and scaling.scaling_status == "STALLED"
                    else " [PROVISIONING]"
                )
                (
                    controller
                    >> Edge(label="Tailscale mesh", style="dashed")
                    >> icon_cls(f"{prov_key}-provisioning-{idx + 1}{suffix}")
                )

    if any(local_by_tier.values()):
        with Cluster(_PROVIDER_LABELS["local"]):
            for tier_name, tier_nodes in local_by_tier.items():
                if not tier_nodes:
                    continue
                tier_nodes.sort(key=lambda n: n.worker_id)
                with Cluster(f"{tier_name.title()} ({len(tier_nodes)})"):
                    for pulse in tier_nodes:
                        (
                            controller
                            >> Edge(label="Tailscale")
                            >> get_csp_icon("local", "compute")(pulse.worker_id)
                        )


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
        *sorted(
            f"{pulse.worker_id}:{_resolve_node_provider(pulse)}:{_classify_local_tier(pulse) or 'cloud'}"
            for pulse in nodes
        ),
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
                baseline_nodes, oci_pool_nodes, other_cloud_pools, local_by_tier = (
                    _group_topology_nodes(nodes)
                )
                desired_by_provider = _desired_nodes_by_provider(scaling)
                oci_desired = desired_by_provider.get("oci", 0)
                has_oci_pool = bool(
                    oci_pool_nodes
                    or "oci" in desired_by_provider
                    or (has_pool and not desired_by_provider)
                )

                with Cluster(_PROVIDER_LABELS["oci"]):
                    controller = get_csp_icon("oci", "compute")(
                        "Controller\n(hexaqueue-server)"
                    )
                    adb = get_csp_icon("oci", "database")("Oracle ADB\n(hexaqueue_tp)")
                    cas = get_csp_icon("oci", "storage")("Collateral CAS\n(OCI Bucket)")
                    controller >> Edge(label="mTLS / ADB") >> adb
                    controller >> Edge(label="presigned URL") >> cas

                    if baseline_nodes:
                        with Cluster(f"Baseline Workers ({len(baseline_nodes)})"):
                            for pulse in baseline_nodes:
                                (
                                    controller
                                    >> Edge(label="localhost / VCN")
                                    >> get_csp_icon("oci", "compute")(pulse.worker_id)
                                )
                    if oci_pool_nodes or has_oci_pool:
                        _render_burst_pool_cluster(
                            controller,
                            oci_pool_nodes,
                            has_pool=has_oci_pool,
                            desired_nodes=oci_desired,
                            circuit_state=circuit_state,
                            scaling=scaling,
                        )

                _render_other_cloud_and_local(
                    controller,
                    other_cloud_pools,
                    local_by_tier,
                    cas=cas,
                    desired_by_provider=desired_by_provider,
                    scaling=scaling,
                )

            svg_path = Path(f"{out_base}.svg")
            if svg_path.is_file():
                svg_text = svg_path.read_text(encoding="utf-8")
                inlined = _inline_svg_images(
                    annotate_svg_accessibility(svg_text, "Hexaqueue Cluster Topology")
                )
                _TOPOLOGY_SVG_CACHE[cache_key] = inlined
                return inlined
    except Exception as exc:
        _logger.debug(f"Falling back to static topology SVG: {exc}")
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


__all__ = [
    "_inline_svg_images",
    "_resolve_node_provider",
    "_TOPOLOGY_SVG_CACHE",
    "build_cluster_topology_manifest",
    "build_node_metrics_histogram_svg",
    "generate_cluster_topology_svg",
    "get_csp_icon",
    "record_node_metrics_samples",
]
