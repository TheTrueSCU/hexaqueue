"""Job inspection slide-over drawer renderer."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import (
    configure_responsive_drawer,
    dispatch_query,
    render_kv_strip,
)
from nicegui import ui

from hexaqueue_core.domain.cqrs import (
    ExplainJobQuery,
    GetLogsQuery,
)
from hexaqueue_core.domain.explainability import SchedulingDecisionReport
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_dashboard.adapters.ui.inspection_drawer.actions import (
    dispatch_lifecycle_action,
    request_job_cancellation,
)
from hexaqueue_dashboard.adapters.ui.inspection_drawer.timeline import (
    _clear_active_drawer,
    _close_drawer,
    _fmt_ts,
    render_drawer_dag_links,
    render_drawer_explain_and_logs,
    render_drawer_state_timeline,
)
from hexaqueue_dashboard.adapters.ui.state import ActiveDrawerState, DrawerUIState
from hexaqueue_dashboard.adapters.ui.status import (
    STATUS_BADGE_COLORS,
    TERMINAL_DISPLAY_STATES,
    resolve_job_display_status,
)
from hexaqueue_server.domain.models import RunStatusReport


async def _fetch_job_drawer_details(
    pipeline: ExecutionPipeline,
    identity: Identity,
    job: JobSpec,
) -> tuple[
    SchedulingDecisionReport | None,
    str | None,
    list[LogChunk],
    str | None,
    bool,
]:
    is_admin = "admin" in identity.roles
    display_status = resolve_job_display_status(job)
    show_explainability = (
        display_status not in ("RUNNING", "CLEANUP")
        and display_status not in TERMINAL_DISPLAY_STATES
    )
    explain_report: SchedulingDecisionReport | None = None
    explain_error: str | None = None
    if show_explainability:
        try:
            explain_report = await dispatch_query(
                pipeline,
                ExplainJobQuery(
                    job_id=job.id,
                    requesting_user=identity.user_id,
                    is_admin=is_admin,
                ),
            )
        except Exception as exc:
            explain_error = str(exc)

    logs: list[LogChunk] = []
    logs_error: str | None = None
    try:
        logs = await dispatch_query(
            pipeline,
            GetLogsQuery(
                job_id=job.id, tail=50, user_id=identity.user_id, elevate=is_admin
            ),
        )
    except Exception as exc:
        logs_error = str(exc)

    return explain_report, explain_error, logs, logs_error, show_explainability


def _render_job_drawer_contents(
    drawer: Any,
    pipeline: ExecutionPipeline,
    identity: Identity,
    job: JobSpec,
    explain_report: SchedulingDecisionReport | None,
    explain_error: str | None,
    logs: list[LogChunk],
    logs_error: str | None,
    *,
    show_explainability: bool,
    run_report: RunStatusReport | None,
    all_jobs: list[JobSpec] | None,
    on_mutated: Callable[[], Awaitable[None]] | None,
    on_filter_run: Callable[[str], None] | None,
    drawer_state: DrawerUIState | None,
) -> None:
    display_status = resolve_job_display_status(job)
    badge_bg = STATUS_BADGE_COLORS.get(display_status, "#374151")

    with ui.row().classes("w-full items-center justify-between mb-3"):
        ui.label(f"Job: {job.name}").classes("text-lg font-bold")
        ui.button(
            "Close", on_click=lambda: _close_drawer(drawer_state, drawer), icon="close"
        ).props('flat color="grey-3" aria-label="Close inspection drawer"')

    ui.html(
        f'<span style="display:inline-block;padding:3px 10px;border-radius:6px;'
        f"font-size:0.75rem;font-weight:700;background-color:{badge_bg};"
        f'color:#ffffff;">{display_status}</span>',
        sanitize=False,
    )
    render_kv_strip(
        [
            ("Job ID", job.id),
            ("Run ID", job.run_id),
            ("Owner", job.owner),
            ("Worker", job.assigned_worker_id or "—"),
            ("Updated", _fmt_ts(job.updated_at)),
        ],
        extra_classes="mt-2",
        label_classes="text-slate-400",
        value_classes="text-slate-200 font-semibold break-all",
        ui_mod=ui,
    )
    ui.label(f"Command: {job.command}").classes(
        "font-mono text-xs text-slate-300 break-all"
    )
    timeout_display = (
        f"{job.timeout_seconds}s" if job.timeout_seconds is not None else "—"
    )
    deadline_display = (
        job.deadline_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        if job.deadline_at is not None
        else "—"
    )
    render_kv_strip(
        [
            ("Configured Timeout", timeout_display),
            ("Deadline (UTC)", deadline_display),
        ],
        extra_classes="mt-1",
        label_classes="text-slate-400",
        value_classes="text-slate-200",
        ui_mod=ui,
    )

    with ui.row().classes("w-full flex-wrap gap-2 mt-3"):
        if on_filter_run is not None:

            def _filter_to_run() -> None:
                _close_drawer(drawer_state, drawer)
                on_filter_run(job.run_id)

            ui.button(
                "Filter Table to Run", on_click=_filter_to_run, icon="filter_alt"
            ).props(
                'size="sm" color="primary" aria-label="Filter jobs table to this run"'
            )

        if run_report is not None:

            async def _jump_to_run() -> None:
                _close_drawer(drawer_state, drawer)
                from hexaqueue_dashboard.adapters.ui.inspection_drawer.run_drawer import (
                    open_run_inspection_drawer,
                )

                await open_run_inspection_drawer(
                    pipeline,
                    identity,
                    run_report,
                    all_jobs or [],
                    on_mutated=on_mutated,
                    on_filter_run=on_filter_run,
                    drawer_state=drawer_state,
                )

            ui.button("Inspect Run", on_click=_jump_to_run, icon="account_tree").props(
                'size="sm" color="primary" aria-label="Inspect parent run"'
            )

        if display_status not in TERMINAL_DISPLAY_STATES:

            async def _kill_this() -> None:
                await request_job_cancellation(
                    pipeline,
                    identity,
                    job.id,
                    run_report=run_report,
                    all_jobs=all_jobs,
                    on_mutated=on_mutated,
                    close_drawer=lambda: _close_drawer(drawer_state, drawer),
                )

            ui.button(
                "Kill Job", on_click=_kill_this, icon="cancel", color="negative"
            ).props('size="sm" aria-label="Kill inspected job"')
        else:

            async def _rerun_this() -> None:
                _close_drawer(drawer_state, drawer)
                await dispatch_lifecycle_action(
                    pipeline,
                    identity,
                    "rerun_job",
                    job.id,
                    on_mutated,
                )

            ui.button(
                "Rerun Job", on_click=_rerun_this, icon="replay", color="primary"
            ).props('size="sm" aria-label="Rerun inspected job"')

    render_drawer_dag_links(
        drawer,
        pipeline,
        identity,
        job,
        run_report=run_report,
        all_jobs=all_jobs,
        on_mutated=on_mutated,
        on_filter_run=on_filter_run,
    )
    render_drawer_state_timeline(job)
    from hexaqueue_core.domain.placement_explanation import (
        PlacementReasonCode,
        build_placement_explanation,
    )
    from hexaqueue_dashboard.adapters.ui.placement_view import (
        render_placement_explanation_card,
    )

    _is_pending = job.status.state in (JobState.PENDING, JobState.SUBMITTED)
    _queue_tier = next(
        (t.split(":", 1)[1] for t in job.tags if t.startswith("queue:")),
        "default",
    )
    render_placement_explanation_card(
        ui,
        build_placement_explanation(
            job_id=job.id,
            reason_code=(
                PlacementReasonCode.WAITING_FOR_CAPACITY
                if _is_pending
                else PlacementReasonCode.BASELINE_AVAILABLE
            ),
            pool_label="baseline",
            resource_profile=job.requires_arch or "x86",
            queue_tier=_queue_tier,
            is_pending=_is_pending,
            include_native=False,
        ),
    )
    render_drawer_explain_and_logs(
        explain_report,
        explain_error,
        logs,
        logs_error,
        show_explainability=show_explainability,
        pipeline=pipeline,
        identity=identity,
        job_id=job.id,
        default_live_tail=job.status.state is JobState.RUNNING,
        is_terminal=display_status in TERMINAL_DISPLAY_STATES,
        full_page_url=f"/dashboard/ui/logs/{job.id}",
    )


async def open_job_inspection_drawer(
    pipeline: ExecutionPipeline,
    identity: Identity,
    job: JobSpec,
    *,
    run_report: RunStatusReport | None = None,
    all_jobs: list[JobSpec] | None = None,
    on_mutated: Callable[[], Awaitable[None]] | None = None,
    on_filter_run: Callable[[str], None] | None = None,
    drawer_host: Any = None,
    drawer_state: DrawerUIState | None = None,
) -> None:
    """Open slide-over inspection drawer for a job (logs, explainability, DAG links).

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        job: Target JobSpec to inspect.
        run_report: Optional parent RunStatusReport.
        all_jobs: Optional list of all jobs for DAG link resolution.
        on_mutated: Optional async callback invoked after lifecycle mutations.
        on_filter_run: Optional callback to filter the jobs table to a run ID.
        drawer_host: Optional persistent NiceGUI container outside refreshable blocks.
        drawer_state: Optional DrawerUIState for live in-place updates.
    """
    (
        explain_report,
        explain_error,
        logs,
        logs_error,
        show_explainability,
    ) = await _fetch_job_drawer_details(pipeline, identity, job)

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
        _render_job_drawer_contents(
            drawer,
            pipeline,
            identity,
            job,
            explain_report,
            explain_error,
            logs,
            logs_error,
            show_explainability=show_explainability,
            run_report=run_report,
            all_jobs=all_jobs,
            on_mutated=on_mutated,
            on_filter_run=on_filter_run,
            drawer_state=drawer_state,
        )

    if drawer_state is not None:
        drawer_state.active = ActiveDrawerState(
            kind="job", target_id=job.id, card=card, dialog=drawer
        )
    drawer.on("hide", lambda *_: _clear_active_drawer(drawer_state, drawer))
    drawer.open()


__all__ = [
    "_fetch_job_drawer_details",
    "_render_job_drawer_contents",
    "open_job_inspection_drawer",
]
