"""Active nodes board, bastion launcher, inspection drawer, and infra logs."""

from __future__ import annotations

import html
from contextlib import nullcontext
from typing import Any
from uuid import uuid4

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import (
    build_mobile_card_slot,
    configure_responsive_drawer,
    create_responsive_table,
    dispatch_command,
    render_kv_strip,
)
from nicegui import ui

from hexaqueue_core.domain.cqrs import (
    CreateBastionSessionCommand,
)
from hexaqueue_core.domain.infra_logs import InfraLogQueryResult, InfraLogSource
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_dashboard.adapters.ui.nodes_view.notifications import (
    render_burst_pool_status_bar,
    scaling_render_key,
)
from hexaqueue_dashboard.adapters.ui.nodes_view.rows import (
    NODE_TABLE_COLUMNS,
    build_node_rows,
    filter_nodes_for_identity,
)
from hexaqueue_dashboard.adapters.ui.nodes_view.topology import (
    _classify_local_tier,
    build_node_metrics_histogram_svg,
    generate_cluster_topology_svg,
    record_node_metrics_samples,
)
from hexaqueue_dashboard.adapters.ui.state import DrawerUIState
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse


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
        is_local_workstation = _classify_local_tier(pulse) is not None
        if is_local_workstation:
            hb_display = (
                f"{hb_str} (♥)" if pulse.heartbeat_ttl_seconds is not None else hb_str
            )
            scale_down_ttl_str = "N/A (0-cost, ♥ heartbeat)"
            pool_ttl_str = "N/A"
        else:
            hb_display = hb_str
            scale_down_ttl_str = pulse.format_scale_down_ttl()
            pool_ttl_str = (
                f"{pulse.idle_ttl_seconds}s"
                if pulse.idle_ttl_seconds is not None
                else "N/A"
            )
        render_kv_strip(
            [
                ("Scale-Down TTL", scale_down_ttl_str),
                ("Heartbeat Expiry", hb_display),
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


def _render_topology_diagram(
    nodes: list[NodeTelemetryPulse],
    jobs: list[JobSpec] | None,
    scaling: ClusterScalingSnapshot | None,
    *,
    show_csp_details: bool = False,
) -> None:
    """Render the admin-only Cluster Topology SVG diagram."""
    from hexaqueue_core.adapters.topology import render_topology_diagram
    from hexaqueue_core.domain.topology import redact_topology_manifest
    from hexaqueue_dashboard.adapters.ui.nodes_view.manifest import (
        build_cluster_topology_manifest,
        load_default_image_catalog,
        load_default_topology_manifest,
    )

    ui.label("Cluster Topology").classes("text-md font-semibold mt-4")
    base_manifest = load_default_topology_manifest()
    svg_markup: str | bytes | None = None
    if base_manifest is not None:
        image_catalog = load_default_image_catalog()
        merged = build_cluster_topology_manifest(
            nodes,
            scaling=scaling,
            image_catalog=image_catalog,
            base_manifest=base_manifest,
        )
        if not show_csp_details:
            merged = redact_topology_manifest(merged, allow_csp_details=False)
        svg_markup = render_topology_diagram(merged, outformat="svg")
        if isinstance(svg_markup, bytes):
            svg_markup = svg_markup.decode("utf-8", errors="replace")
    if not svg_markup:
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


def _can_view_cluster_topology(identity: Identity | None) -> bool:
    """Return True for admin operators or legacy unauthenticated unit test calls."""
    if identity is None:
        return True
    role_names = {str(r).lower() for r in (getattr(identity, "roles", ()) or ())}
    return "admin" in role_names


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
    show_csp_details: bool = False,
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
        show_csp_details: When ``True``, reveal raw CSP pool IDs and tags.
    """
    if metrics_history is not None:
        record_node_metrics_samples(metrics_history, nodes)

    show_topology = _can_view_cluster_topology(identity)
    visible_nodes = filter_nodes_for_identity(nodes, identity)

    section_heading = (
        "Active Nodes & Cluster Topology" if show_topology else "Active Nodes"
    )
    ui.label(section_heading).classes("text-lg font-semibold mt-4")
    if show_topology:
        render_burst_pool_status_bar(
            scaling,
            pipeline=pipeline,
            identity=identity,
            on_reconciled=on_reconciled,
            node_table_ref=node_table_ref,
            show_csp_details=show_csp_details,
        )
    rows = build_node_rows(
        visible_nodes,
        jobs,
        scaling=scaling if show_topology else None,
        include_provisioning_ghosts=show_topology,
    )
    if not rows:
        if node_table_ref is not None:
            node_table_ref.clear()
        empty_msg = (
            "No active worker nodes reporting telemetry."
            if show_topology
            else "No personal or team worker nodes active."
        )
        ui.label(empty_msg).classes("text-slate-300 text-sm")
    else:
        _render_active_nodes_table(
            visible_nodes,
            rows,
            jobs,
            pipeline=pipeline,
            identity=identity,
            drawer_state=drawer_state,
            metrics_history=metrics_history,
            node_table_ref=node_table_ref,
            scaling=scaling,
        )

    if show_topology:
        _render_topology_diagram(
            nodes, jobs, scaling, show_csp_details=show_csp_details
        )
    _render_live_node_metrics(visible_nodes, metrics_history)
    _render_infra_logs_panel(pipeline=pipeline, identity=identity)


def _render_active_nodes_table(
    visible_nodes: list[NodeTelemetryPulse],
    rows: list[dict[str, object]],
    jobs: list[JobSpec] | None,
    *,
    pipeline: ExecutionPipeline | None,
    identity: Identity | None,
    drawer_state: DrawerUIState | None,
    metrics_history: dict[str, list[dict[str, float | str]]] | None,
    node_table_ref: dict[str, Any] | None,
    scaling: ClusterScalingSnapshot | None,
) -> None:
    """Render the responsive Active Nodes table with row/action handlers."""
    nodes_by_id = {n.worker_id: n for n in visible_nodes}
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


def _format_infra_logs_plain_text(
    result: InfraLogQueryResult,
    *,
    show_csp_details: bool = True,
) -> str:
    """Format InfraLogQueryResult entries as safe plain-text lines."""
    if not result.enabled:
        return result.status_message or "Infrastructure log search is disabled."
    if not result.entries:
        if show_csp_details:
            return f"No infrastructure log entries found ({result.provider})."
        return "No infrastructure log entries found."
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
    "build_node_metrics_histogram_svg",
    "build_node_rows",
    "generate_cluster_topology_svg",
    "NODE_TABLE_COLUMNS",
    "open_node_inspection_drawer",
    "record_node_metrics_samples",
    "render_burst_pool_status_bar",
    "render_nodes_section",
    "scaling_render_key",
]


__all__ = [
    "_format_infra_logs_plain_text",
    "open_node_inspection_drawer",
    "render_nodes_section",
]
