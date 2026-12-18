"""Run and group inspection slide-over drawer renderers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from contextlib import nullcontext
from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import (
    configure_responsive_drawer,
    render_kv_strip,
)
from nicegui import ui

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_dashboard.adapters.ui.inspection_drawer.actions import (
    dispatch_lifecycle_action,
    open_cancel_group_dialog,
    open_cancel_run_dialog,
)
from hexaqueue_dashboard.adapters.ui.inspection_drawer.job_drawer import (
    _fetch_job_drawer_details,
    _render_job_drawer_contents,
    open_job_inspection_drawer,
)
from hexaqueue_dashboard.adapters.ui.inspection_drawer.stats import (
    _compute_jobs_stats,
    _render_jobs_stats_card,
)
from hexaqueue_dashboard.adapters.ui.inspection_drawer.timeline import (
    _clear_active_drawer,
    _close_drawer,
    render_drawer_run_timeline,
)
from hexaqueue_dashboard.adapters.ui.state import ActiveDrawerState, DrawerUIState
from hexaqueue_dashboard.adapters.ui.status import (
    STATUS_BADGE_COLORS,
    TERMINAL_DISPLAY_STATES,
    resolve_group_display_status,
    resolve_job_display_status,
    resolve_run_display_status,
)
from hexaqueue_server.domain.models import RunStatusReport


def _render_run_drawer_contents(
    drawer: Any,
    pipeline: ExecutionPipeline,
    identity: Identity,
    run_report: RunStatusReport,
    run_jobs: list[JobSpec],
    all_jobs: list[JobSpec],
    *,
    on_mutated: Callable[[], Awaitable[None]] | None,
    on_filter_run: Callable[[str], None] | None,
    drawer_state: DrawerUIState | None,
) -> None:
    run_status = resolve_run_display_status(run_report)
    badge_bg = STATUS_BADGE_COLORS.get(run_status, "#374151")
    stats = _compute_jobs_stats(run_jobs)

    with ui.row().classes("w-full items-center justify-between mb-3"):
        ui.label(f"Run: {run_report.name or run_report.run_id}").classes(
            "text-lg font-bold"
        )
        ui.button(
            "Close", on_click=lambda: _close_drawer(drawer_state, drawer), icon="close"
        ).props('flat color="grey-3" aria-label="Close inspection drawer"')

    ui.html(
        f'<span style="display:inline-block;padding:3px 10px;border-radius:6px;'
        f"font-size:0.75rem;font-weight:700;background-color:{badge_bg};"
        f'color:#ffffff;">{run_status}</span>',
        sanitize=False,
    )
    render_kv_strip(
        [
            ("Run ID", run_report.run_id),
            ("Completed", f"{run_report.completed_jobs}/{run_report.total_jobs}"),
            ("Running", run_report.running_jobs),
            ("Failed", run_report.failed_jobs),
        ],
        extra_classes="mt-2",
        label_classes="text-slate-400",
        value_classes="text-slate-200 font-semibold break-all",
        ui_mod=ui,
    )
    _render_jobs_stats_card(stats)

    with ui.row().classes("w-full flex-wrap gap-2 mt-3"):
        if on_filter_run is not None:

            def _filter_to_run() -> None:
                _close_drawer(drawer_state, drawer)
                on_filter_run(run_report.run_id)

            ui.button(
                "Filter Jobs Table to Run",
                on_click=_filter_to_run,
                icon="filter_alt",
            ).props(
                'size="sm" color="primary" aria-label="Filter jobs table to this run"'
            )

        has_outstanding = (run_report.pending_jobs + run_report.running_jobs) > 0
        if run_status not in TERMINAL_DISPLAY_STATES and has_outstanding:

            def _cancel_this_run() -> None:
                _close_drawer(drawer_state, drawer)
                open_cancel_run_dialog(
                    run_report.run_id,
                    lambda: dispatch_lifecycle_action(
                        pipeline,
                        identity,
                        "cancel_run",
                        run_report.run_id,
                        on_mutated,
                    ),
                )

            ui.button(
                "Cancel Run",
                on_click=_cancel_this_run,
                icon="stop_circle",
                color="negative",
            ).props('size="sm" aria-label="Cancel inspected run"')
        elif not has_outstanding:
            has_failed_jobs = run_report.failed_jobs > 0 or any(
                getattr(j.status, "outcome", None) is not None
                and str(j.status.outcome).upper()
                in ("FAILED", "TIMED_OUT", "CANCELLED")
                for j in run_jobs
            )
            if has_failed_jobs:

                async def _rerun_failed_jobs() -> None:
                    _close_drawer(drawer_state, drawer)
                    await dispatch_lifecycle_action(
                        pipeline,
                        identity,
                        "rerun_run",
                        run_report.run_id,
                        on_mutated,
                        failed_only=True,
                    )

                ui.button(
                    "Rerun Failed Jobs",
                    on_click=_rerun_failed_jobs,
                    icon="replay",
                    color="warning",
                ).props('size="sm" aria-label="Rerun failed jobs in inspected run"')

            async def _rerun_all_jobs() -> None:
                _close_drawer(drawer_state, drawer)
                await dispatch_lifecycle_action(
                    pipeline,
                    identity,
                    "rerun_run",
                    run_report.run_id,
                    on_mutated,
                    failed_only=False,
                )

            ui.button(
                "Rerun Run",
                on_click=_rerun_all_jobs,
                icon="refresh",
                color="primary",
            ).props('size="sm" aria-label="Rerun all jobs in inspected run"')

    render_drawer_run_timeline(run_report, run_jobs)

    ui.label("Jobs in Run").classes("text-sm font-semibold mt-4")
    for job in run_jobs:

        async def _inspect_child(target: JobSpec = job) -> None:
            _close_drawer(drawer_state, drawer)
            await open_job_inspection_drawer(
                pipeline,
                identity,
                target,
                run_report=run_report,
                all_jobs=all_jobs,
                on_mutated=on_mutated,
                on_filter_run=on_filter_run,
                drawer_state=drawer_state,
            )

        ui.button(
            f"{job.name} ({resolve_job_display_status(job)})",
            on_click=_inspect_child,
            icon="visibility",
        ).props(
            f'flat color="grey-3" align="left" aria-label="Inspect job {job.id}"'
        ).classes("w-full justify-start")


async def open_run_inspection_drawer(
    pipeline: ExecutionPipeline,
    identity: Identity,
    run_report: RunStatusReport,
    all_jobs: list[JobSpec],
    *,
    on_mutated: Callable[[], Awaitable[None]] | None = None,
    on_filter_run: Callable[[str], None] | None = None,
    drawer_host: Any = None,
    drawer_state: DrawerUIState | None = None,
) -> None:
    """Open slide-over inspection drawer for a pipeline Run and its child jobs.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        run_report: Target RunStatusReport instance.
        all_jobs: All jobs in the current snapshot.
        on_mutated: Optional async callback invoked after lifecycle mutations.
        on_filter_run: Optional callback to filter the jobs table to a run ID.
        drawer_host: Optional persistent NiceGUI container outside refreshable blocks.
        drawer_state: Optional DrawerUIState for live in-place updates.
    """
    run_jobs = [j for j in all_jobs if j.run_id == run_report.run_id]

    resolved_host = drawer_state.host if drawer_state is not None else drawer_host
    host_ctx: Any = nullcontext()
    if resolved_host is not None:
        resolved_host.clear()
        host_ctx = resolved_host

    with (
        host_ctx,
        configure_responsive_drawer(ui.dialog()) as drawer,
        ui.card().classes(
            "w-full sm:w-[520px] max-w-[100vw] h-full overflow-y-auto p-4 sm:p-6"
        ) as card,
    ):
        _render_run_drawer_contents(
            drawer,
            pipeline,
            identity,
            run_report,
            run_jobs,
            all_jobs,
            on_mutated=on_mutated,
            on_filter_run=on_filter_run,
            drawer_state=drawer_state,
        )

    if drawer_state is not None:
        drawer_state.active = ActiveDrawerState(
            kind="run", target_id=run_report.run_id, card=card, dialog=drawer
        )
    drawer.on("hide", lambda *_: _clear_active_drawer(drawer_state, drawer))
    drawer.open()


def _summarize_group_metrics(group_jobs: list[JobSpec]) -> dict[str, Any]:
    """Compute aggregate status counts and elapsed span for a group job list."""
    stats = _compute_jobs_stats(group_jobs)
    return {
        "total": stats.total,
        "completed": stats.completed,
        "failed": stats.failed,
        "running": stats.running,
        "pending": stats.pending,
        "cancelled": stats.cancelled,
        "active": stats.active,
        "elapsed_seconds": stats.elapsed_seconds,
        "stats": stats,
    }


def _render_group_drawer_contents(
    drawer: Any,
    pipeline: ExecutionPipeline,
    identity: Identity,
    run_report: RunStatusReport,
    group_path: tuple[str, ...],
    group_jobs: list[JobSpec],
    all_jobs: list[JobSpec],
    *,
    on_mutated: Callable[[], Awaitable[None]] | None,
    on_filter_run: Callable[[str], None] | None,
    drawer_state: DrawerUIState | None,
) -> None:
    group_label = "/".join(group_path)
    group_status = resolve_group_display_status(group_jobs)
    badge_bg = STATUS_BADGE_COLORS.get(group_status, "#374151")
    metrics = _summarize_group_metrics(group_jobs)

    with ui.row().classes("w-full items-center justify-between mb-3"):
        ui.label(f"Group: {group_label}").classes("text-lg font-bold")
        ui.button(
            "Close", on_click=lambda: _close_drawer(drawer_state, drawer), icon="close"
        ).props('flat color="grey-3" aria-label="Close inspection drawer"')

    ui.html(
        f'<span style="display:inline-block;padding:3px 10px;border-radius:6px;'
        f"font-size:0.75rem;font-weight:700;background-color:{badge_bg};"
        f'color:#ffffff;">{group_status}</span>',
        sanitize=False,
    )
    render_kv_strip(
        [
            ("Run ID", run_report.run_id),
            ("Group", group_label),
            ("Completed", f"{metrics['completed']}/{metrics['total']}"),
            ("Running", metrics["running"]),
            ("Failed", metrics["failed"]),
            ("Duration", f"{metrics['elapsed_seconds']:.1f}s"),
        ],
        extra_classes="mt-2",
        label_classes="text-slate-400",
        value_classes="text-slate-200 font-semibold break-all",
        ui_mod=ui,
    )
    _render_jobs_stats_card(metrics["stats"])

    with ui.row().classes("w-full flex-wrap gap-2 mt-3"):
        if on_filter_run is not None:

            def _filter_to_group() -> None:
                _close_drawer(drawer_state, drawer)
                on_filter_run(f"{run_report.run_id}:{group_label}")

            ui.button(
                "Filter Jobs Table to Group",
                on_click=_filter_to_group,
                icon="filter_alt",
            ).props(
                'size="sm" color="primary" aria-label="Filter jobs table to this group"'
            )

        async def _jump_to_run() -> None:
            _close_drawer(drawer_state, drawer)
            await open_run_inspection_drawer(
                pipeline,
                identity,
                run_report,
                all_jobs,
                on_mutated=on_mutated,
                on_filter_run=on_filter_run,
                drawer_state=drawer_state,
            )

        ui.button(
            "Inspect Parent Run",
            on_click=_jump_to_run,
            icon="account_tree",
        ).props('size="sm" color="primary" aria-label="Inspect parent run"')

        if metrics["active"] > 0:

            def _cancel_this_group() -> None:
                _close_drawer(drawer_state, drawer)
                open_cancel_group_dialog(
                    run_report.run_id,
                    group_path,
                    metrics["active"],
                    lambda: dispatch_lifecycle_action(
                        pipeline,
                        identity,
                        "cancel_group",
                        run_report.run_id,
                        on_mutated,
                        group_path=group_path,
                    ),
                )

            ui.button(
                "Cancel Group",
                on_click=_cancel_this_group,
                icon="stop_circle",
                color="negative",
            ).props(f'size="sm" aria-label="Cancel group {group_label}"')

    ui.label("Jobs in Group").classes("text-sm font-semibold mt-4")
    for job in group_jobs:

        async def _inspect_child(target: JobSpec = job) -> None:
            _close_drawer(drawer_state, drawer)
            await open_job_inspection_drawer(
                pipeline,
                identity,
                target,
                run_report=run_report,
                all_jobs=all_jobs,
                on_mutated=on_mutated,
                on_filter_run=on_filter_run,
                drawer_state=drawer_state,
            )

        ui.button(
            f"{job.name} ({resolve_job_display_status(job)})",
            on_click=_inspect_child,
            icon="visibility",
        ).props(
            f'flat color="grey-3" align="left" aria-label="Inspect job {job.id}"'
        ).classes("w-full justify-start")


async def open_group_inspection_drawer(
    pipeline: ExecutionPipeline,
    identity: Identity,
    run_report: RunStatusReport,
    group_path: Sequence[str],
    all_jobs: list[JobSpec],
    *,
    group_jobs_override: list[JobSpec] | None = None,
    on_mutated: Callable[[], Awaitable[None]] | None = None,
    on_filter_run: Callable[[str], None] | None = None,
    drawer_host: Any = None,
    drawer_state: DrawerUIState | None = None,
) -> None:
    """Open slide-over inspection drawer for a hierarchical group subtree.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        run_report: Parent RunStatusReport instance.
        group_path: Hierarchical group path prefix segments to inspect.
        all_jobs: All jobs in the current snapshot.
        group_jobs_override: Optional explicit job list for auto-grouped prefix nodes.
        on_mutated: Optional async callback invoked after lifecycle mutations.
        on_filter_run: Optional callback to filter the jobs table to this group.
        drawer_host: Optional persistent NiceGUI container outside refreshable blocks.
        drawer_state: Optional DrawerUIState for live in-place updates.
    """
    prefix = tuple(group_path)
    group_jobs = (
        list(group_jobs_override)
        if group_jobs_override is not None
        else [
            job
            for job in all_jobs
            if job.run_id == run_report.run_id
            and job.group_path[: len(prefix)] == prefix
        ]
    )

    resolved_host = drawer_state.host if drawer_state is not None else drawer_host
    host_ctx: Any = nullcontext()
    if resolved_host is not None:
        resolved_host.clear()
        host_ctx = resolved_host

    with (
        host_ctx,
        configure_responsive_drawer(ui.dialog()) as drawer,
        ui.card().classes(
            "w-full sm:w-[520px] max-w-[100vw] h-full overflow-y-auto p-4 sm:p-6"
        ) as card,
    ):
        _render_group_drawer_contents(
            drawer,
            pipeline,
            identity,
            run_report,
            prefix,
            group_jobs,
            all_jobs,
            on_mutated=on_mutated,
            on_filter_run=on_filter_run,
            drawer_state=drawer_state,
        )

    if drawer_state is not None:
        drawer_state.active = ActiveDrawerState(
            kind="group",
            target_id=f"{run_report.run_id}:{'/'.join(prefix)}",
            card=card,
            dialog=drawer,
        )
    drawer.on("hide", lambda *_: _clear_active_drawer(drawer_state, drawer))
    drawer.open()


async def refresh_active_drawer(
    pipeline: ExecutionPipeline,
    identity: Identity,
    drawer_state: DrawerUIState,
    jobs: list[JobSpec],
    runs: list[RunStatusReport],
    *,
    on_mutated: Callable[[], Awaitable[None]] | None = None,
    on_filter_run: Callable[[str], None] | None = None,
) -> None:
    """Refresh the currently open slide-over drawer in place on SSE updates.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        drawer_state: DrawerUIState holding the open drawer handle.
        jobs: Latest JobSpec list from the cluster snapshot.
        runs: Latest RunStatusReport list from the cluster snapshot.
        on_mutated: Optional async callback invoked after lifecycle mutations.
        on_filter_run: Optional callback to filter the jobs table to a run ID.

    Notes/Architectural Intent:
        Clears and re-populates the existing `ui.card()` inside `ui.dialog()`
        so operators see live job/run status, timeline, and log updates without
        the slide-over closing or flickering.
    """
    active = drawer_state.active
    if active is None:
        return

    runs_by_id = {r.run_id: r for r in runs}
    if active.kind == "job":
        job = next((j for j in jobs if j.id == active.target_id), None)
        if job is None:
            return
        (
            explain_report,
            explain_error,
            logs,
            logs_error,
            show_explainability,
        ) = await _fetch_job_drawer_details(pipeline, identity, job)
        active.card.clear()
        with active.card:
            _render_job_drawer_contents(
                active.dialog,
                pipeline,
                identity,
                job,
                explain_report,
                explain_error,
                logs,
                logs_error,
                show_explainability=show_explainability,
                run_report=runs_by_id.get(job.run_id),
                all_jobs=jobs,
                on_mutated=on_mutated,
                on_filter_run=on_filter_run,
                drawer_state=drawer_state,
            )
    elif active.kind == "run":
        run_report = runs_by_id.get(active.target_id)
        if run_report is None:
            return
        run_jobs = [j for j in jobs if j.run_id == run_report.run_id]
        active.card.clear()
        with active.card:
            _render_run_drawer_contents(
                active.dialog,
                pipeline,
                identity,
                run_report,
                run_jobs,
                jobs,
                on_mutated=on_mutated,
                on_filter_run=on_filter_run,
                drawer_state=drawer_state,
            )
    elif active.kind == "group":
        run_id, _, raw_group = active.target_id.partition(":")
        run_report = runs_by_id.get(run_id)
        prefix = tuple(raw_group.split("/")) if raw_group else ()
        if run_report is None or not prefix:
            return
        group_jobs = [
            job
            for job in jobs
            if job.run_id == run_report.run_id
            and job.group_path[: len(prefix)] == prefix
        ]
        active.card.clear()
        with active.card:
            _render_group_drawer_contents(
                active.dialog,
                pipeline,
                identity,
                run_report,
                prefix,
                group_jobs,
                jobs,
                on_mutated=on_mutated,
                on_filter_run=on_filter_run,
                drawer_state=drawer_state,
            )


__all__ = [
    "open_group_inspection_drawer",
    "open_run_inspection_drawer",
    "refresh_active_drawer",
]
