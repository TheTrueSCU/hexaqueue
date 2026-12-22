"""Collateral & Quarantine board table wiring and main section renderer."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import (
    action_group_row,
    build_mobile_card_slot,
    create_responsive_table,
    dispatch_command,
    dispatch_query,
    toolbar_row,
)
from nicegui import ui

from hexaqueue_core.domain.collateral import (
    CollateralGcSettingsStatus,
    CollateralTier,
)
from hexaqueue_core.domain.cqrs import (
    GetCollateralGcConfigQuery,
    ListCollateralQuery,
    ListComputeNodesQuery,
    PromoteCollateralCommand,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
from hexaqueue_dashboard.adapters.ui.collateral_view.dialogs import (
    _open_delete_dialog,
    _open_gc_config_dialog,
    _open_purge_selected_dialog,
    _open_purge_unused_dialog,
    open_collateral_inspection_drawer,
)
from hexaqueue_dashboard.adapters.ui.collateral_view.rows import (
    _ADMIN_WORKER_CACHE_COLUMN,
    COLLATERAL_TABLE_COLUMNS,
    _format_bytes_human,
    build_collateral_rows,
    filter_purgeable_selected_rows,
)
from hexaqueue_dashboard.adapters.ui.state import DrawerUIState


def _wire_collateral_table_events(
    table: Any,
    rows_by_id: dict[str, dict[str, Any]],
    pipeline: ExecutionPipeline,
    identity: Identity,
    *,
    is_admin: bool,
    on_mutated: Any,
    drawer_state: DrawerUIState | None = None,
) -> None:
    """Attach inspect, promote, delete, and row-click handlers to the table."""

    def _resolve_row(args: Any) -> dict[str, Any] | None:
        if isinstance(args, list) and len(args) >= 2 and isinstance(args[1], dict):
            return rows_by_id.get(str(args[1].get("id", "")))
        if isinstance(args, dict):
            return rows_by_id.get(str(args.get("id", "")))
        return None

    def _on_inspect(ev: object) -> None:
        row = _resolve_row(getattr(ev, "args", None))
        if row is not None:
            open_collateral_inspection_drawer(
                row, is_admin=is_admin, drawer_state=drawer_state
            )

    async def _on_promote(ev: object) -> None:
        row = _resolve_row(getattr(ev, "args", None))
        if row is None or not row.get("can_promote"):
            return
        try:
            await dispatch_command(
                pipeline,
                PromoteCollateralCommand(
                    collateral_id=row["id"],
                    user_id=identity.user_id,
                    elevate=True,
                ),
            )
            ui.notify(f"Promoted {row['filename']} to PERMANENT", type="positive")
            await on_mutated()
        except Exception as exc:  # noqa: BLE001
            ui.notify(f"Promote failed: {exc}", type="negative")

    def _on_delete(ev: object) -> None:
        row = _resolve_row(getattr(ev, "args", None))
        if row is None or not row.get("can_delete") or row.get("in_use"):
            return
        _open_delete_dialog(
            pipeline,
            identity,
            row,
            is_admin=is_admin,
            on_mutated=on_mutated,
        )

    table.on("inspect_collateral", _on_inspect)
    table.on("rowClick", _on_inspect)
    table.on("promote_collateral", _on_promote)
    table.on("delete_collateral", _on_delete)


_COLLATERAL_SCAN_BADGE_HTML = """
            <q-badge
                :style="{ backgroundColor: props.row.badge_bg, color: '#ffffff', fontWeight: 700 }"
                class="px-2 py-1 text-xs rounded"
            >
                {{ props.row.state }}
                <q-tooltip v-if="props.row.has_verdict_detail">
                    {{ props.row.verdict }}
                </q-tooltip>
            </q-badge>
"""

_COLLATERAL_ACTIONS_HTML = """
                <q-btn
                    dense flat round size="sm" icon="visibility" color="primary"
                    :aria-label="'Inspect collateral ' + props.row.filename"
                    @click.stop="$parent.$emit('inspect_collateral', props.row)"
                >
                    <q-tooltip>Inspect collateral metadata &amp; quarantine details</q-tooltip>
                </q-btn>
                <q-btn
                    v-if="props.row.can_promote"
                    dense flat round size="sm" icon="verified" color="blue-8"
                    :aria-label="'Promote ' + props.row.filename + ' to Permanent'"
                    @click.stop="$parent.$emit('promote_collateral', props.row)"
                >
                    <q-tooltip>Promote to Permanent</q-tooltip>
                </q-btn>
                <q-btn
                    v-if="props.row.can_delete"
                    :disable="props.row.in_use"
                    dense flat round size="sm" icon="delete" color="red-8"
                    :aria-label="'Delete collateral ' + props.row.filename"
                    @click.stop="$parent.$emit('delete_collateral', props.row)"
                >
                    <q-tooltip>
                        {{ props.row.in_use ? 'Cannot delete collateral referenced by active jobs or pinned' : 'Delete collateral' }}
                    </q-tooltip>
                </q-btn>
"""

_COLLATERAL_MOBILE_CARD_SLOT = build_mobile_card_slot(
    title_expr="props.row.filename",
    subtitle_expr="props.row.id + ' · ' + props.row.sha256_short + ' · ' + props.row.size_display",
    badge_html=_COLLATERAL_SCAN_BADGE_HTML,
    actions_html=_COLLATERAL_ACTIONS_HTML,
    selectable=True,
    select_disable_expr="!props.row.can_delete || props.row.in_use",
    select_aria_expr="'Select collateral ' + props.row.filename",
    exclude_fields=("filename", "kind_tier", "state", "actions"),
)

_COLLATERAL_SECONDARY_COLUMNS = (
    "owner",
    "ttl_remaining",
    "auto_removal",
    "worker_caches",
)


def _attach_collateral_slots(table: Any) -> None:
    """Register WCAG AA badge, multiline cache, and action slots on the table."""
    table.add_slot(
        "body-cell-filename",
        """
        <q-td :props="props">
            <div class="column">
                <span class="text-body2">{{ props.row.filename }}</span>
                <span
                    class="text-caption text-grey-5 font-mono"
                    style="font-size: 0.7rem; line-height: 1.15; white-space: normal;"
                >
                    {{ props.row.sha256_short }}
                    <q-tooltip>
                        {{ props.row.id }} · {{ props.row.sha256_short }} · {{ props.row.size_display }}
                    </q-tooltip>
                </span>
            </div>
        </q-td>
        """,
    )
    table.add_slot(
        "body-cell-kind_tier",
        """
        <q-td :props="props">
            <div class="column items-center q-gutter-xs">
                <q-badge
                    :style="{ backgroundColor: props.row.tier_bg, color: '#ffffff', fontWeight: 700 }"
                    class="px-2 py-0.5 text-xs rounded"
                >
                    {{ props.row.tier }}
                </q-badge>
                <q-badge
                    style="background-color: #334155; color: #ffffff; font-weight: 600;"
                    class="px-2 py-0.5 text-xs rounded"
                >
                    {{ props.row.kind }}
                </q-badge>
            </div>
        </q-td>
        """,
    )
    table.add_slot(
        "body-cell-state",
        f"""
        <q-td :props="props">
            {_COLLATERAL_SCAN_BADGE_HTML}
        </q-td>
        """,
    )
    table.add_slot(
        "body-cell-usage_display",
        """
        <q-td :props="props">
            <div class="whitespace-pre-line font-mono text-xs">
                {{ props.value }}
            </div>
        </q-td>
        """,
    )
    table.add_slot(
        "body-cell-worker_caches",
        """
        <q-td :props="props">
            <div class="whitespace-pre-line font-mono text-xs">
                {{ props.row.worker_caches_multiline }}
            </div>
        </q-td>
        """,
    )
    table.add_slot(
        "body-selection",
        """
        <q-td auto-width>
            <q-checkbox
                dense
                :model-value="props.selected"
                :disable="!props.row.can_delete || props.row.in_use"
                :aria-label="'Select collateral ' + props.row.filename"
                @update:model-value="props.selected = $event"
            />
        </q-td>
        """,
    )
    table.add_slot(
        "body-cell-actions",
        f"""
        <q-td :props="props">
            <div class="row justify-end q-gutter-xs no-wrap">
                {_COLLATERAL_ACTIONS_HTML}
            </div>
        </q-td>
        """,
    )


async def render_collateral_section(
    pipeline: ExecutionPipeline,
    identity: Identity,
    jobs: list[JobSpec],
    nodes: list[NodeTelemetryPulse],
    *,
    is_admin: bool,
    on_mutated: Any,
    drawer_state: DrawerUIState | None = None,
) -> None:
    """Render the Collateral & Quarantine management table board.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        jobs: Current cluster JobSpec list for active-job reference checks.
        nodes: Current worker NodeTelemetryPulse list for CAS cache visibility.
        is_admin: Whether the caller is viewing with administrative privileges.
        on_mutated: Async callback invoked after promote or delete mutations.
        drawer_state: Optional ``DrawerUIState`` for persistent slide-over drawer.

    Notes/Architectural Intent:
        Uses the same sortable, paginated `ui.table` layout, WCAG AA badge
        palette, right-hand slide-over inspection drawer, and compact icon
        action slot as the Jobs and Active Nodes boards.
    """
    ui.label("Collateral & Quarantine").classes("text-lg font-semibold mt-4")

    try:
        bundles = await dispatch_query(
            pipeline,
            ListCollateralQuery(user_id=identity.user_id, elevate=is_admin),
        )
    except Exception as exc:  # noqa: BLE001
        ui.label(f"Collateral inventory unavailable: {exc}").classes(
            "text-sm text-amber-300 mt-2"
        )
        return

    cache_nodes: Sequence[Any] = nodes
    if is_admin:
        try:
            compute_nodes = await dispatch_query(
                pipeline,
                ListComputeNodesQuery(user_id=identity.user_id, elevate=True),
            )
            if compute_nodes:
                cache_nodes = [*nodes, *compute_nodes]
        except Exception:  # noqa: BLE001
            cache_nodes = nodes

    gc_status: CollateralGcSettingsStatus | None = None
    try:
        gc_status = await dispatch_query(
            pipeline,
            GetCollateralGcConfigQuery(user_id=identity.user_id, elevate=is_admin),
        )
    except Exception:  # noqa: BLE001
        gc_status = None
    default_ttl_seconds = gc_status.max_age_seconds if gc_status is not None else 86400

    rows = build_collateral_rows(
        bundles,
        jobs,
        cache_nodes,
        is_admin=is_admin,
        identity=identity,
        default_ttl_seconds=default_ttl_seconds,
    )
    eligible_rows = [
        r
        for r in rows
        if r["tier"] == CollateralTier.TEMPORARY.value
        and not r["in_use"]
        and (is_admin or r["owner"] == identity.user_id)
    ]
    eligible_count = len(eligible_rows)
    reclaimable_bytes = sum(int(r["size_bytes"]) for r in eligible_rows)
    purge_label = (
        f"Purge Unused Temporary ({eligible_count}, {_format_bytes_human(reclaimable_bytes)})"
        if eligible_count > 0
        else "Purge Unused Temporary (0)"
    )
    with toolbar_row(ui_mod=ui):
        ui.label(f"{len(rows)} bundle(s) registered").classes("text-xs text-slate-300")
        with action_group_row(ui_mod=ui):
            if is_admin:
                ui.button(
                    "GC Settings",
                    icon="tune",
                    on_click=lambda: _open_gc_config_dialog(
                        pipeline,
                        identity,
                        gc_status,
                        on_mutated=on_mutated,
                    ),
                ).props(
                    'outline size="sm" color="secondary" aria-label="Configure collateral GC settings"'
                )
            purge_selected_btn = ui.button(
                "Purge Selected (0)",
                icon="delete_sweep",
                color="negative",
            ).props(
                'dense disable text-color="white" aria-label="Purge selected collateral"'
            )
            purge_props = (
                'dense text-color="white" aria-label="Purge unused temporary collateral"'
                if eligible_count > 0
                else 'dense disable text-color="white" aria-label="Purge unused temporary collateral"'
            )
            ui.button(
                purge_label,
                icon="cleaning_services",
                color="negative",
                on_click=lambda: _open_purge_unused_dialog(
                    pipeline,
                    identity,
                    eligible_count,
                    reclaimable_bytes,
                    is_admin=is_admin,
                    on_mutated=on_mutated,
                ),
            ).props(purge_props)

    if not rows:
        ui.label("No collateral bundles registered.").classes(
            "text-sm text-slate-300 mt-2"
        )
        return

    columns = (
        [
            *COLLATERAL_TABLE_COLUMNS[:-1],
            _ADMIN_WORKER_CACHE_COLUMN,
            COLLATERAL_TABLE_COLUMNS[-1],
        ]
        if is_admin
        else list(COLLATERAL_TABLE_COLUMNS)
    )
    table = create_responsive_table(
        columns=columns,
        rows=rows,
        row_key="id",
        secondary_columns=_COLLATERAL_SECONDARY_COLUMNS,
        selection="multiple",
        pagination={"rowsPerPage": 15, "sortBy": "filename", "descending": False},
        mobile_card_slot=_COLLATERAL_MOBILE_CARD_SLOT,
        ui_mod=ui,
    )

    def _sync_purge_selected_button(*_args: object) -> None:
        eligible_sel = filter_purgeable_selected_rows(
            getattr(table, "selected", []) or []
        )
        cnt = len(eligible_sel)
        if cnt > 0:
            sel_bytes = sum(int(r.get("size_bytes", 0)) for r in eligible_sel)
            purge_selected_btn.set_text(
                f"Purge Selected ({cnt}, {_format_bytes_human(sel_bytes)})"
            )
            purge_selected_btn.enable()
        else:
            purge_selected_btn.set_text("Purge Selected (0)")
            purge_selected_btn.disable()

    def _clear_selection() -> None:
        table.selected.clear()
        _sync_purge_selected_button()

    purge_selected_btn.on_click(
        lambda: _open_purge_selected_dialog(
            pipeline,
            identity,
            list(getattr(table, "selected", []) or []),
            is_admin=is_admin,
            on_mutated=on_mutated,
            on_cleared=_clear_selection,
        )
    )
    table.on("selection", _sync_purge_selected_button)

    _attach_collateral_slots(table)
    rows_by_id = {row["id"]: row for row in rows}
    _wire_collateral_table_events(
        table,
        rows_by_id,
        pipeline,
        identity,
        is_admin=is_admin,
        on_mutated=on_mutated,
        drawer_state=drawer_state,
    )


__all__ = ["render_collateral_section"]
