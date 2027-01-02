"""Cluster snapshot fetching and selective refresh helpers for NiceGUI console."""

from __future__ import annotations

import asyncio
import importlib.resources
import inspect
import json
import time
from pathlib import Path
from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_core.adapters.logging import get_logger
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from nicegui import ui

from hexaqueue_core.domain.cqrs import (
    ClusterStatsReport,
    GetClusterScalingQuery,
    GetNodesQuery,
    GetQueueStatsQuery,
    ListJobsQuery,
    ListRunsQuery,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_dashboard.adapters.ui.nodes_view import (
    build_burst_pool_rows,
    build_node_rows,
    record_node_metrics_samples,
    scaling_render_key,
)
from hexaqueue_dashboard.adapters.ui.state import ConsoleUIState
from hexaqueue_server.domain.models import RunStatusReport
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse

_logger = get_logger(__name__)


def _resolve_static_dir() -> Path | None:
    """Resolve the static asset directory using PEP 451/616 importlib.resources.

    Returns:
        Path to static asset directory if present, otherwise None.
    """
    try:
        traversable = importlib.resources.files(
            "hexaqueue_dashboard.adapters"
        ).joinpath("static")
        if traversable.is_dir():
            if isinstance(traversable, Path):
                return traversable
            candidate = Path(str(traversable))
            if candidate.is_dir():
                return candidate
    except (TypeError, FileNotFoundError, ModuleNotFoundError) as exc:
        _logger.debug(
            f"Could not resolve dashboard static dir via importlib.resources: {exc}"
        )
    fallback = Path(__file__).parent / "static"
    return fallback if fallback.is_dir() else None


def _resolve_lead_team_owners(
    identity: Identity,
    rbac_store: object | None,
) -> frozenset[str] | None:
    """Return allowed owner IDs when a non-admin caller holds ``lead_teams``."""
    if rbac_store is None or not hasattr(rbac_store, "list_team_members"):
        return None
    claims = getattr(identity, "claims", None) or {}
    raw_lead_teams = claims.get("lead_teams") if isinstance(claims, dict) else ()
    lead_teams = [str(t).strip() for t in (raw_lead_teams or ()) if str(t).strip()]
    if not lead_teams:
        return None
    allowed: set[str] = {identity.user_id}
    list_members = getattr(rbac_store, "list_team_members", None)
    if not callable(list_members):
        return None
    for team_id in lead_teams:
        for membership in list_members(team_id):
            allowed.add(str(membership.principal_id))
    return frozenset(allowed)


_IDLE_JOBS_REFRESH_SECONDS = 15.0


async def _dispatch_query_offloop(pipeline: ExecutionPipeline, query: Any) -> Any:
    """Execute a CQRS query without blocking the NiceGUI asyncio event loop."""
    result = await asyncio.to_thread(pipeline.execute, query)
    if inspect.isawaitable(result):
        return await result
    return result


def _should_refresh_jobs_runs(
    stats: ClusterStatsReport,
    ui_state: ConsoleUIState | None,
    kpi_key: tuple[int, int, int, int, int],
    now: float,
) -> bool:
    """Return True when `/v1/jobs` and `/v1/runs` must be re-fetched from the controller."""
    if ui_state is None or ui_state.cached_jobs_runs is None:
        return True
    if stats.pending_jobs > 0 or stats.running_jobs > 0:
        return True
    if ui_state.last_kpi_key != kpi_key:
        return True
    return (now - ui_state.last_jobs_runs_fetch) >= _IDLE_JOBS_REFRESH_SECONDS


async def _fetch_cluster_snapshot(
    pipeline: ExecutionPipeline,
    identity: Identity,
    *,
    elevate_admin: bool | None = None,
    ui_state: ConsoleUIState | None = None,
    rbac_store: object | None = None,
) -> tuple[
    ClusterStatsReport,
    list[NodeTelemetryPulse],
    list[JobSpec],
    list[RunStatusReport],
    str,
]:
    """Fetch cluster stats, active nodes, jobs, runs, and a stable diff fingerprint.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        elevate_admin: Optional view-role override bounded by ``identity.roles``.
        ui_state: Optional ConsoleUIState updated with latest ClusterScalingSnapshot.
        rbac_store: Optional RBAC store used to expand ``team_lead`` visibility.

    Returns:
        Tuple of ``(stats, nodes, jobs, runs, fingerprint)``.
    """
    is_admin = (
        ("admin" in identity.roles)
        if elevate_admin is None
        else (elevate_admin and "admin" in identity.roles)
    )
    stats: ClusterStatsReport = await _dispatch_query_offloop(
        pipeline, GetQueueStatsQuery()
    )
    nodes: list[NodeTelemetryPulse] = await _dispatch_query_offloop(
        pipeline, GetNodesQuery()
    )
    scaling: ClusterScalingSnapshot | None = None
    try:
        scaling = await _dispatch_query_offloop(
            pipeline,
            GetClusterScalingQuery(user_id=identity.user_id, elevate=is_admin),
        )
    except Exception:  # noqa: BLE001
        scaling = None
    if ui_state is not None:
        ui_state.latest_scaling = scaling
    kpi_key = (
        stats.total_jobs,
        stats.pending_jobs,
        stats.running_jobs,
        stats.completed_jobs,
        stats.failed_jobs,
    )
    now = time.monotonic()
    cached = (
        ui_state.cached_jobs_runs
        if ui_state is not None
        and not _should_refresh_jobs_runs(stats, ui_state, kpi_key, now)
        else None
    )
    if cached is None:
        lead_allowed_owners = (
            None
            if is_admin
            else await asyncio.to_thread(
                _resolve_lead_team_owners, identity, rbac_store
            )
        )
        fetch_elevated = is_admin or lead_allowed_owners is not None
        jobs = await _dispatch_query_offloop(
            pipeline, ListJobsQuery(user_id=identity.user_id, elevate=fetch_elevated)
        )
        runs = await _dispatch_query_offloop(
            pipeline, ListRunsQuery(user_id=identity.user_id, elevate=fetch_elevated)
        )
        if lead_allowed_owners is not None:
            jobs = [j for j in jobs if j.owner in lead_allowed_owners]
            runs = [r for r in runs if r.owner in lead_allowed_owners]
        if ui_state is not None:
            ui_state.cached_jobs_runs = (jobs, runs)
            ui_state.last_jobs_runs_fetch = now
            ui_state.last_kpi_key = kpi_key
    else:
        jobs, runs = cached
    scaling_fp = (
        {
            "status": scaling.scaling_status,
            "csp": scaling.csp_lifecycle_state,
            "desired": scaling.pool_state.desired_nodes if scaling.pool_state else 0,
            "current": scaling.pool_state.current_nodes if scaling.pool_state else 0,
            "ready": scaling.pool_state.ready_nodes if scaling.pool_state else 0,
            "pool_states": [
                (pid, ps.desired_nodes, ps.current_nodes, ps.ready_nodes)
                for pid, ps in scaling.pool_states.items()
            ],
            "circuit": (scaling.pool_circuit or {}).get("state"),
            "decision": scaling.last_decision.action if scaling.last_decision else None,
        }
        if scaling is not None
        else None
    )
    fingerprint = json.dumps(
        {
            "kpi": {
                "total_jobs": stats.total_jobs,
                "pending_jobs": stats.pending_jobs,
                "running_jobs": stats.running_jobs,
                "completed_jobs": stats.completed_jobs,
                "failed_jobs": stats.failed_jobs,
                "node_count": len(nodes),
            },
            "nodes": [
                (
                    n.worker_id,
                    n.active_jobs,
                    round(n.cpu_utilization_pct, 1),
                    n.memory_used_mb,
                    round(n.load_average[0], 2),
                )
                for n in nodes
            ],
            "node_ts": [n.timestamp.isoformat() for n in nodes],
            "node_ttl": [
                (n.format_scale_down_ttl(), n.heartbeat_ttl_seconds) for n in nodes
            ],
            "scaling": scaling_fp,
            "jobs_runs": {
                "jobs": [
                    (
                        j.id,
                        str(j.state),
                        str(j.outcome),
                        j.assigned_worker_id,
                        str(j.updated_at),
                    )
                    for j in jobs
                ],
                "runs": [
                    (
                        r.run_id,
                        str(r.state),
                        str(r.outcome),
                        r.completed_jobs,
                        r.running_jobs,
                        r.failed_jobs,
                    )
                    for r in runs
                ],
            },
        },
        sort_keys=True,
    )
    return stats, nodes, jobs, runs, fingerprint


def _try_update_nodes_table_in_place(
    ui_state: ConsoleUIState,
    nodes: list[Any],
    jobs: list[JobSpec],
) -> bool:
    """Update the active nodes and burst pool tables in place without tearing down the tab."""
    table = ui_state.node_table_ref.get("table")
    prev_workers = ui_state.node_table_ref.get("workers")
    next_workers = tuple(sorted(n.worker_id for n in nodes))
    prev_scaling_key = ui_state.node_table_ref.get("scaling_key")
    next_scaling_key = scaling_render_key(ui_state.latest_scaling)
    if (
        table is None
        or prev_workers != next_workers
        or prev_scaling_key != next_scaling_key
    ):
        return False
    record_node_metrics_samples(ui_state.node_metrics_history, nodes)
    ui_state.node_table_ref["nodes_by_id"] = {n.worker_id: n for n in nodes}
    ui_state.node_table_ref["jobs"] = jobs
    table.rows = build_node_rows(nodes, jobs, scaling=ui_state.latest_scaling)
    table.update()
    pool_table = ui_state.node_table_ref.get("pool_table")
    if pool_table is not None:
        pool_table.rows = build_burst_pool_rows(
            ui_state.latest_scaling,
            show_csp_details=ui_state.show_csp_details,
        )
        pool_table.update()
    return True


def _apply_body_refresh(
    ui_state: ConsoleUIState,
    next_data: tuple[Any, list[Any], list[JobSpec], list[Any], str],
    cluster_body: Any,
    *,
    force: bool,
) -> None:
    """Refresh cluster body, updating the active nodes table in place when possible."""
    if (
        not force
        and ui_state.tab == "nodes"
        and _try_update_nodes_table_in_place(ui_state, next_data[1], next_data[2])
    ):
        return
    cluster_body.refresh()


def _selective_refresh_needed(
    tab: str,
    prev_fp: str,
    next_fp: str,
    *,
    force: bool,
) -> tuple[bool, bool, bool]:
    """Determine (any_changed, refresh_kpi, refresh_body) for selective SSE updates.

    Args:
        tab: Active console tab identifier.
        prev_fp: Previous JSON snapshot fingerprint.
        next_fp: Next JSON snapshot fingerprint.
        force: Whether manual/forced refresh was requested.

    Returns:
        Tuple of ``(any_changed, refresh_kpi, refresh_body)``.

    Notes/Architectural Intent:
        Prevents background node heartbeats from re-rendering the Jobs table or
        DAG tree, and keeps History Explorer steady while browsing pages.
    """
    any_changed = force or next_fp != prev_fp
    if force:
        return True, True, True
    if not any_changed:
        return False, False, False
    prev_parts = json.loads(prev_fp)
    next_parts = json.loads(next_fp)
    refresh_kpi = next_parts.get("kpi") != prev_parts.get("kpi")
    if tab in ("jobs", "runs"):
        refresh_body = next_parts.get("jobs_runs") != prev_parts.get("jobs_runs")
    elif tab == "nodes":
        refresh_body = (
            next_parts.get("nodes") != prev_parts.get("nodes")
            or next_parts.get("node_ts") != prev_parts.get("node_ts")
            or next_parts.get("node_ttl") != prev_parts.get("node_ttl")
            or next_parts.get("scaling") != prev_parts.get("scaling")
        )
    elif tab == "fairshare":
        refresh_body = next_parts.get("jobs_runs") != prev_parts.get(
            "jobs_runs"
        ) or next_parts.get("nodes") != prev_parts.get("nodes")
    else:
        refresh_body = False
    any_changed = (
        next_parts.get("kpi") != prev_parts.get("kpi")
        or next_parts.get("nodes") != prev_parts.get("nodes")
        or next_parts.get("jobs_runs") != prev_parts.get("jobs_runs")
        or (
            tab == "nodes"
            and (
                next_parts.get("node_ts") != prev_parts.get("node_ts")
                or next_parts.get("node_ttl") != prev_parts.get("node_ttl")
                or next_parts.get("scaling") != prev_parts.get("scaling")
            )
        )
    )
    return any_changed, refresh_kpi, refresh_body


def _render_kpi_cards(
    cards: list[tuple[str, str, Any]],
) -> None:
    """Render clickable summary KPI cards for the operator console.

    Args:
        cards: Sequence of ``(label_text, aria_label, click_handler)`` tuples.

    Notes/Architectural Intent:
        Extracts KPI card rendering from `_render_console_panel` to avoid
        repetitive card markup and keep cognitive complexity low.
    """
    with ui.row().classes("w-full flex-wrap gap-4 mt-4"):
        for label_text, aria_label, on_click in cards:
            with (
                ui.card()
                .classes("p-4 cursor-pointer hover:ring-2 hover:ring-blue-500")
                .props(f'role="button" tabindex="0" aria-label="{aria_label}"')
                .on("click", on_click)
            ):
                ui.label(label_text).classes("font-semibold")


def _resolve_is_admin_view(identity: Identity, active_role: str) -> bool:
    """Return True only when the operator holds ``admin`` and is viewing as admin."""
    return active_role == "admin" and "admin" in identity.roles


__all__ = [
    "_apply_body_refresh",
    "_fetch_cluster_snapshot",
    "_render_kpi_cards",
    "_resolve_is_admin_view",
    "_resolve_static_dir",
    "_selective_refresh_needed",
    "_try_update_nodes_table_in_place",
]
