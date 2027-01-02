"""Burst-pool status bar, scaling controls, and notification settings dialogs."""

from __future__ import annotations

from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import (
    action_group_row,
    build_mobile_card_slot,
    create_responsive_table,
    dispatch_command,
    dispatch_query,
    render_kv_strip,
)
from nicegui import ui

from hexaqueue_core.domain.cqrs import (
    GetNotificationSettingsQuery,
    GetUserNotificationPreferencesQuery,
    ReconcileCapacityCommand,
    SendTestNotificationCommand,
    SetClusterIntakeCommand,
    UpdateNotificationSettingsCommand,
    UpdateUserNotificationPreferencesCommand,
)
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationOwnershipScope,
    NotificationTrigger,
)
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_dashboard.adapters.ui.nodes_view.rows import (
    BURST_POOL_COLUMNS,
    _ordered_pool_ids,
    _pool_states_map,
    _total_current_nodes,
    _total_desired_nodes,
    _total_ready_nodes,
    build_burst_pool_rows,
)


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
            int(str((scaling.pool_circuits.get(pid) or {}).get("trip_count") or 0)),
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
        int(str(circuit.get("trip_count") or 0)),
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


def _format_pool_heading(
    pool_rows: list[dict[str, object]],
    scaling: ClusterScalingSnapshot,
    *,
    show_csp_details: bool,
) -> str:
    """Format the burst-pool status card heading respecting ``show_csp_details``."""
    if len(pool_rows) > 1:
        return f"Burst Pools ({len(pool_rows)} configured)"
    if pool_rows:
        return f"Burst Pool: {pool_rows[0]['pool_label']}"
    if show_csp_details:
        return f"Burst Pool: {scaling.pool_id or 'default'}"
    return "Burst Pool"


def render_burst_pool_status_bar(
    scaling: ClusterScalingSnapshot | None,
    *,
    pipeline: ExecutionPipeline | None = None,
    identity: Identity | None = None,
    on_reconciled: Any = None,
    node_table_ref: dict[str, Any] | None = None,
    show_csp_details: bool = False,
) -> None:
    """Render Burst Pool & Autoscaler status bar and priority-ordered multi-pool table.

    Args:
        scaling: Cached ClusterScalingSnapshot, or None if unavailable.
        pipeline: Optional ExecutionPipeline for triggering ReconcileCapacityCommand.
        identity: Optional authenticated Identity for operator/admin role-gating.
        on_reconciled: Optional callback invoked after manual reconciliation succeeds.
        node_table_ref: Optional mutable dict storing live ``ui.table`` handles for
            flicker-free in-place updates.
        show_csp_details: When ``True``, reveal raw CSP pool IDs and tags.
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
    pool_rows = build_burst_pool_rows(scaling, show_csp_details=show_csp_details)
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
    retry_after = float(str(circuit.get("retry_after_seconds") or 0.0))
    trip_count = int(str(circuit.get("trip_count") or 0))
    trip_reason = circuit.get("reason")
    pool_heading = _format_pool_heading(
        pool_rows, scaling, show_csp_details=show_csp_details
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
                ("CSP State" if show_csp_details else "Pool State", csp_state),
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


__all__ = [
    "render_burst_pool_status_bar",
    "scaling_render_key",
]
