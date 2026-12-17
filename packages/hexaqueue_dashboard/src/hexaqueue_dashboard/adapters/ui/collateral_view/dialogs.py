"""Collateral inspection drawer and delete/purge/GC dialogs."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import (
    configure_responsive_drawer,
    dispatch_command,
    render_kv_strip,
)
from nicegui import ui

from hexaqueue_core.domain.collateral import (
    CollateralGcSettingsStatus,
)
from hexaqueue_core.domain.cqrs import (
    DeleteCollateralCommand,
    PurgeUnusedCollateralCommand,
    UpdateCollateralGcConfigCommand,
)
from hexaqueue_dashboard.adapters.ui.collateral_view.rows import (
    _format_bytes_human,
    filter_purgeable_selected_rows,
)
from hexaqueue_dashboard.adapters.ui.state import DrawerUIState


def _open_delete_dialog(
    pipeline: ExecutionPipeline,
    identity: Identity,
    row: dict[str, Any],
    *,
    is_admin: bool,
    on_mutated: Any,
) -> None:
    """Open a confirmation dialog before deleting a collateral bundle."""
    dialog = ui.dialog()
    with (
        dialog,
        ui.card().classes(
            "bg-slate-900 border border-slate-700 p-4 w-full sm:w-96 max-w-[100vw]"
        ),
    ):
        ui.label("Confirm Collateral Deletion").classes("text-base font-semibold")
        ui.label(
            f"Delete '{row['filename']}' ({row['id']})? This cannot be undone."
        ).classes("text-sm text-slate-300 mt-1")
        with ui.row().classes("w-full justify-end gap-2 mt-4"):
            ui.button("Cancel", on_click=dialog.close).props(
                'flat color="grey-3" aria-label="Cancel collateral deletion"'
            )

            async def _confirm_delete() -> None:
                dialog.close()
                try:
                    await dispatch_command(
                        pipeline,
                        DeleteCollateralCommand(
                            collateral_id=row["id"],
                            user_id=identity.user_id,
                            elevate=is_admin,
                        ),
                    )
                    ui.notify(f"Deleted collateral {row['filename']}", type="positive")
                    await on_mutated()
                except Exception as exc:  # noqa: BLE001
                    ui.notify(f"Delete failed: {exc}", type="negative")

            ui.button("Delete", color="negative", on_click=_confirm_delete).props(
                'aria-label="Confirm delete collateral"'
            )
    dialog.open()


def _parse_optional_pos_int_input(raw: Any) -> int | None:
    """Parse an optional positive integer text/numeric input (blank -> None)."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    val = int(text)
    if val < 1:
        msg = "Value must be >= 1"
        raise ValueError(msg)
    return val


def _open_gc_config_dialog(
    pipeline: ExecutionPipeline,
    identity: Identity,
    current_status: CollateralGcSettingsStatus | None,
    *,
    on_mutated: Any,
) -> None:
    """Open admin-only modal to view and persist CollateralGcConfig via ClusterSettingsPort."""
    base = current_status or CollateralGcSettingsStatus()
    dialog = ui.dialog()
    with (
        dialog,
        ui.card().classes(
            "bg-slate-900 border border-slate-700 p-4 sm:p-5 w-full sm:w-[460px] max-w-[100vw]"
        ),
    ):
        ui.label("Collateral Garbage Collection Settings").classes(
            "text-base font-semibold text-slate-100"
        )
        drift_note = " (Config Drift)" if base.config_drift else ""
        render_kv_strip(
            [
                ("Source", base.source.value.upper()),
                ("Precedence", base.precedence.value),
                (
                    "Runner",
                    f"{'Active' if base.runner_active else 'Stopped'}{drift_note}",
                ),
            ],
            extra_classes="mt-1 mb-3",
            label_classes="text-slate-400",
            value_classes="text-slate-200 font-semibold",
            ui_mod=ui,
        )

        enabled_switch = ui.switch(
            "Enable Background Collateral GC",
            value=base.enabled,
        ).props('aria-label="Enable background collateral GC"')
        interval_in = ui.number(
            "Sweep Interval (seconds)",
            value=base.interval_seconds,
            min=1.0,
        ).classes("w-full")
        max_age_in = ui.input(
            "Default Temporary TTL (seconds, blank = disabled)",
            value="" if base.max_age_seconds is None else str(base.max_age_seconds),
        ).classes("w-full")
        watermark_in = ui.input(
            "High Watermark (bytes, blank = disabled)",
            value=""
            if base.high_watermark_bytes is None
            else str(base.high_watermark_bytes),
        ).classes("w-full")

        async def _save_gc_config() -> None:
            try:
                interval_val = float(interval_in.value or 300.0)
                if interval_val <= 0.0:
                    msg = "Sweep interval must be > 0"
                    raise ValueError(msg)
                max_age_val = _parse_optional_pos_int_input(max_age_in.value)
                watermark_val = _parse_optional_pos_int_input(watermark_in.value)
            except Exception as exc:  # noqa: BLE001
                ui.notify(f"Invalid GC settings: {exc}", type="negative")
                return

            try:
                updated = await dispatch_command(
                    pipeline,
                    UpdateCollateralGcConfigCommand(
                        enabled=bool(enabled_switch.value),
                        interval_seconds=interval_val,
                        max_age_seconds=max_age_val,
                        clear_max_age=max_age_val is None,
                        high_watermark_bytes=watermark_val,
                        clear_high_watermark=watermark_val is None,
                        user_id=identity.user_id,
                        elevate=True,
                    ),
                )
                ui.notify(
                    f"Collateral GC updated (enabled={updated.enabled}, "
                    f"interval={updated.interval_seconds}s, ttl={updated.max_age_seconds}s)",
                    type="positive",
                )
                dialog.close()
                await on_mutated()
            except Exception as exc:  # noqa: BLE001
                ui.notify(f"Failed to update GC settings: {exc}", type="negative")

        with ui.row().classes("w-full justify-end gap-2 mt-4"):
            ui.button("Cancel", on_click=dialog.close).props(
                'flat color="grey-3" aria-label="Cancel collateral GC settings"'
            )
            ui.button("Save GC Config", icon="save", on_click=_save_gc_config).props(
                'color="primary" aria-label="Save collateral GC settings"'
            )
    dialog.open()


def open_collateral_inspection_drawer(
    row: dict[str, Any],
    *,
    is_admin: bool,
    drawer_state: DrawerUIState | None = None,
) -> None:
    """Open slide-over inspection drawer for a collateral bundle.

    Args:
        row: Row dictionary produced by ``build_collateral_rows``.
        is_admin: Whether to include admin-only quarantine verdicts and cache nodes.
        drawer_state: Optional ``DrawerUIState`` hosting the persistent drawer.

    Notes/Architectural Intent:
        Uses the same right-anchored full-height slide-over drawer pattern as
        ``open_job_inspection_drawer`` and ``open_node_inspection_drawer`` to keep
        the main Collateral table narrow while preserving full CAS diagnostics.
    """
    host_ctx = (
        drawer_state.host
        if drawer_state is not None and drawer_state.host is not None
        else nullcontext()
    )
    with (
        host_ctx,
        configure_responsive_drawer(ui.dialog()) as drawer,
        ui.card().classes(
            "w-full sm:w-[480px] max-w-[100vw] h-full overflow-y-auto p-4 sm:p-6"
        ),
    ):
        with ui.row().classes("w-full items-center justify-between"):
            ui.label(f"Collateral: {row['filename']}").classes("text-lg font-semibold")
            ui.button(icon="close", on_click=drawer.close).props(
                'flat round dense aria-label="Close collateral inspection drawer"'
            )

        with ui.row().classes("items-center gap-2 mt-2"):
            ui.badge(row["state"]).style(
                f"background-color: {row['badge_bg']}; color: #ffffff; font-weight: 700;"
            )
            ui.badge(row["tier"]).style(
                f"background-color: {row['tier_bg']}; color: #ffffff; font-weight: 700;"
            )
            ui.badge(row["kind"]).style(
                "background-color: #334155; color: #ffffff; font-weight: 700;"
            )

        details = [
            f"Bundle ID: {row['id']}",
            f"Owner: {row['owner']}",
            f"SHA-256: {row.get('sha256_checksum', row['sha256_short'])}",
            f"Size: {row['size_bytes']} bytes",
            f"Active Usage: {row['usage_display']}",
            f"TTL: {row.get('ttl_remaining', 'Default')}",
            f"Auto-Removal: {row['auto_removal']}",
        ]
        for line in details:
            ui.label(line).classes("text-xs font-mono text-slate-200 mt-1 break-all")

        if is_admin:
            ui.label("Worker CAS Cache Copies").classes(
                "text-sm font-semibold text-slate-100 mt-4"
            )
            ui.label(row["worker_caches_multiline"]).classes(
                "text-xs font-mono text-slate-300 whitespace-pre-line mt-1"
            )
            if row.get("has_verdict_detail"):
                ui.label("Quarantine Verdict").classes(
                    "text-sm font-semibold text-amber-300 mt-4"
                )
                ui.label(row["verdict"]).classes("text-xs text-amber-200 mt-1")

        with ui.row().classes("w-full justify-end mt-6"):
            ui.button("Close", on_click=drawer.close).props(
                'flat color="grey-3" aria-label="Close collateral details"'
            )
    drawer.open()


def _open_purge_selected_dialog(
    pipeline: ExecutionPipeline,
    identity: Identity,
    selected_rows: list[dict[str, Any]],
    *,
    is_admin: bool,
    on_mutated: Any,
    on_cleared: Any = None,
) -> None:
    """Open a confirmation dialog before deleting selected eligible collateral."""
    eligible = filter_purgeable_selected_rows(selected_rows)
    if not eligible:
        return
    total_bytes = sum(int(r.get("size_bytes", 0)) for r in eligible)
    size_label = _format_bytes_human(total_bytes)
    preview_names = [str(r.get("filename", r.get("id", ""))) for r in eligible[:10]]
    remaining = len(eligible) - len(preview_names)
    dialog = ui.dialog()
    with (
        dialog,
        ui.card().classes(
            "bg-slate-900 border border-slate-700 p-4 w-full sm:w-96 max-w-[100vw]"
        ),
    ):
        ui.label("Confirm Purge Selected Collateral").classes("text-base font-semibold")
        ui.label(
            f"Delete {len(eligible)} selected bundle(s) ({size_label})? This cannot be undone."
        ).classes("text-sm text-slate-300 mt-1")
        with ui.column().classes("w-full gap-0.5 mt-2 max-h-40 overflow-y-auto"):
            for name in preview_names:
                ui.label(f"• {name}").classes("text-xs font-mono text-slate-200")
            if remaining > 0:
                ui.label(f"… and {remaining} more").classes("text-xs text-slate-400")
        with ui.row().classes("w-full justify-end gap-2 mt-4"):
            ui.button("Cancel", on_click=dialog.close).props(
                'flat color="grey-3" aria-label="Cancel purge selected collateral"'
            )

            async def _confirm_purge_selected() -> None:
                dialog.close()
                deleted = 0
                reclaimed = 0
                errors: list[str] = []
                for row in eligible:
                    try:
                        await dispatch_command(
                            pipeline,
                            DeleteCollateralCommand(
                                collateral_id=str(row["id"]),
                                user_id=identity.user_id,
                                elevate=is_admin,
                            ),
                        )
                        deleted += 1
                        reclaimed += int(row.get("size_bytes", 0))
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"{row.get('filename', row['id'])}: {exc}")
                if callable(on_cleared):
                    on_cleared()
                if deleted > 0:
                    ui.notify(
                        f"Deleted {deleted} selected bundle(s) ({_format_bytes_human(reclaimed)} reclaimed)",
                        type="positive" if not errors else "warning",
                    )
                if errors:
                    ui.notify(
                        f"Failed to delete {len(errors)} bundle(s): {errors[0]}",
                        type="negative",
                    )
                await on_mutated()

            ui.button(
                "Purge Selected", color="negative", on_click=_confirm_purge_selected
            ).props('aria-label="Confirm purge selected collateral"')
    dialog.open()


def _open_purge_unused_dialog(
    pipeline: ExecutionPipeline,
    identity: Identity,
    eligible_count: int,
    reclaimable_bytes: int,
    *,
    is_admin: bool,
    on_mutated: Any,
) -> None:
    """Open a confirmation dialog before purging unused temporary collateral."""
    dialog = ui.dialog()
    size_label = _format_bytes_human(reclaimable_bytes)
    scope_label = "all owners" if is_admin else "your account"
    with (
        dialog,
        ui.card().classes(
            "bg-slate-900 border border-slate-700 p-4 w-full sm:w-96 max-w-[100vw]"
        ),
    ):
        ui.label("Confirm Unused Temporary Purge").classes("text-base font-semibold")
        ui.label(
            f"Purge {eligible_count} unused TEMPORARY bundle(s) ({size_label}) "
            f"for {scope_label}? Pinned and active-job bundles will be skipped."
        ).classes("text-sm text-slate-300 mt-1")
        with ui.row().classes("w-full justify-end gap-2 mt-4"):
            ui.button("Cancel", on_click=dialog.close).props(
                'flat color="grey-3" aria-label="Cancel purge unused collateral"'
            )

            async def _confirm_purge() -> None:
                dialog.close()
                try:
                    result = await dispatch_command(
                        pipeline,
                        PurgeUnusedCollateralCommand(
                            user_id=identity.user_id,
                            elevate=is_admin,
                            all_owners=is_admin,
                            dry_run=False,
                        ),
                    )
                    reclaimed = _format_bytes_human(int(result.reclaimed_bytes))
                    ui.notify(
                        f"Purged {result.deleted_count} unused bundle(s) ({reclaimed} reclaimed)",
                        type="positive",
                    )
                    await on_mutated()
                except Exception as exc:  # noqa: BLE001
                    ui.notify(f"Purge failed: {exc}", type="negative")

            ui.button("Purge", color="negative", on_click=_confirm_purge).props(
                'aria-label="Confirm purge unused temporary collateral"'
            )
    dialog.open()


__all__ = [
    "_open_delete_dialog",
    "_open_gc_config_dialog",
    "_open_purge_selected_dialog",
    "_open_purge_unused_dialog",
    "_parse_optional_pos_int_input",
    "open_collateral_inspection_drawer",
]
