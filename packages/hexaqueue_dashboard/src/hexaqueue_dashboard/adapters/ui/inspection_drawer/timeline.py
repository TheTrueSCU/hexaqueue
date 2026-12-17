"""Timeline, DAG link, explainability, and log-viewer helpers for drawers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import (
    render_kv_strip,
)
from nicegui import ui

from hexaqueue_core.domain.explainability import SchedulingDecisionReport
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_dashboard.adapters.ui.logs_view import render_live_log_viewer
from hexaqueue_dashboard.adapters.ui.state import DrawerUIState
from hexaqueue_dashboard.adapters.ui.status import (
    resolve_job_display_status,
    resolve_run_display_status,
)
from hexaqueue_server.domain.models import RunStatusReport


def render_drawer_dag_links(
    drawer: Any,
    pipeline: ExecutionPipeline,
    identity: Identity,
    job: JobSpec,
    *,
    run_report: RunStatusReport | None,
    all_jobs: list[JobSpec] | None,
    on_mutated: Callable[[], Awaitable[None]] | None,
    on_filter_run: Callable[[str], None] | None,
) -> None:
    """Render clickable upstream parent and downstream child job navigation buttons.

    Args:
        drawer: Active NiceGUI dialog instance.
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        job: Currently inspected JobSpec.
        run_report: Parent RunStatusReport if available.
        all_jobs: All jobs in the current snapshot for resolving links.
        on_mutated: Optional mutation callback.
        on_filter_run: Optional run filter callback.
    """
    jobs_by_id = {j.id: j for j in (all_jobs or [])}
    parents = run_report.dependencies.get(job.id, []) if run_report else []
    children = [
        cid
        for cid, p_list in (run_report.dependencies.items() if run_report else [])
        if job.id in p_list
    ]
    if not parents and not children:
        return

    ui.label("DAG Relationships").classes("text-sm font-semibold mt-4")
    with ui.row().classes("w-full flex-wrap gap-2 mt-1"):
        for pid in parents:
            parent_job = jobs_by_id.get(pid)
            if parent_job is not None:

                async def _jump_parent(target: JobSpec = parent_job) -> None:
                    drawer.close()
                    from hexaqueue_dashboard.adapters.ui.inspection_drawer.job_drawer import (
                        open_job_inspection_drawer,
                    )

                    await open_job_inspection_drawer(
                        pipeline,
                        identity,
                        target,
                        run_report=run_report,
                        all_jobs=all_jobs,
                        on_mutated=on_mutated,
                        on_filter_run=on_filter_run,
                    )

                ui.button(f"Parent: {pid}", on_click=_jump_parent).props(
                    f'size="sm" color="primary" aria-label="Inspect parent job {pid}"'
                )
        for cid in children:
            child_job = jobs_by_id.get(cid)
            if child_job is not None:

                async def _jump_child(target: JobSpec = child_job) -> None:
                    drawer.close()
                    from hexaqueue_dashboard.adapters.ui.inspection_drawer.job_drawer import (
                        open_job_inspection_drawer,
                    )

                    await open_job_inspection_drawer(
                        pipeline,
                        identity,
                        target,
                        run_report=run_report,
                        all_jobs=all_jobs,
                        on_mutated=on_mutated,
                        on_filter_run=on_filter_run,
                    )

                ui.button(f"Child: {cid}", on_click=_jump_child).props(
                    f'size="sm" color="primary" aria-label="Inspect child job {cid}"'
                )


def _fmt_ts(ts: Any) -> str:
    """Format an optional datetime timestamp for timeline display.

    Args:
        ts: Optional datetime or ISO string.

    Returns:
        Formatted UTC timestamp string or ``unknown``.

    Notes/Architectural Intent:
        Keeps timeline rendering resilient when unit-test fixtures omit
        or supply naive datetimes.
    """
    if ts is None:
        return "unknown"
    if hasattr(ts, "strftime"):
        return str(ts.strftime("%Y-%m-%d %H:%M:%S UTC"))
    return str(ts)


def render_drawer_state_timeline(job: JobSpec) -> None:
    """Render chronological state-change event log for a job.

    Args:
        job: Target JobSpec whose lifecycle timestamps are displayed.

    Notes/Architectural Intent:
        Present from the moment a job enters the system (creation timestamp)
        and tracks worker assignment and latest state transition/reason.
    """
    display_status = resolve_job_display_status(job)
    events: list[tuple[str, str]] = [
        (_fmt_ts(job.created_at), "Created / Submitted (PENDING)"),
    ]
    if job.assigned_worker_id:
        events.append(
            (_fmt_ts(job.updated_at), f"Assigned to worker {job.assigned_worker_id}")
        )
    reason_suffix = f" ({job.status.reason})" if job.status.reason else ""
    if display_status != "PENDING" or reason_suffix:
        events.append(
            (_fmt_ts(job.updated_at), f"State: {display_status}{reason_suffix}")
        )

    ui.label("State Timeline").classes("text-sm font-semibold mt-4")
    with ui.column().classes("w-full gap-1 mt-1 pl-3 border-l-2 border-slate-600"):
        for timestamp_str, description in events:
            ui.label(f"{timestamp_str} — {description}").classes(
                "text-xs font-mono text-slate-200"
            )


def render_drawer_run_timeline(
    run_report: RunStatusReport,
    run_jobs: list[JobSpec],
) -> None:
    """Render chronological event log for a pipeline Run and its child jobs.

    Args:
        run_report: Target RunStatusReport instance.
        run_jobs: Child JobSpec instances belonging to the run.

    Notes/Architectural Intent:
        Combines run-level timestamps (`created_at`, `updated_at`) with child
        job transitions sorted by `updated_at` so operators can trace run
        progress without leaving the slide-over.
    """
    run_status = resolve_run_display_status(run_report)
    events: list[tuple[str, str]] = [
        (
            _fmt_ts(run_report.created_at),
            f"Run submitted ({run_report.total_jobs} jobs)",
        ),
    ]
    sorted_jobs = sorted(
        run_jobs,
        key=lambda j: str(j.updated_at or j.created_at or ""),
    )
    for job in sorted_jobs[-25:]:
        job_status = resolve_job_display_status(job)
        if (
            job_status == "PENDING"
            and not job.assigned_worker_id
            and not job.status.reason
        ):
            continue
        worker_part = f" on {job.assigned_worker_id}" if job.assigned_worker_id else ""
        reason_part = f" ({job.status.reason})" if job.status.reason else ""
        events.append(
            (
                _fmt_ts(job.updated_at),
                f"{job.name} ({job.id}): {job_status}{worker_part}{reason_part}",
            )
        )
    events.append(
        (
            _fmt_ts(run_report.updated_at),
            f"Run state: {run_status} ({run_report.completed_jobs}/{run_report.total_jobs} completed, "
            f"{run_report.failed_jobs} failed)",
        )
    )

    ui.label("Run Event Log").classes("text-sm font-semibold mt-4")
    with ui.column().classes("w-full gap-1 mt-1 pl-3 border-l-2 border-slate-600"):
        for timestamp_str, description in events:
            ui.label(f"{timestamp_str} — {description}").classes(
                "text-xs font-mono text-slate-200"
            )


def render_drawer_explain_and_logs(
    explain_report: SchedulingDecisionReport | None,
    explain_error: str | None,
    logs: list[LogChunk],
    logs_error: str | None,
    *,
    show_explainability: bool = True,
    pipeline: ExecutionPipeline | None = None,
    identity: Identity | None = None,
    job_id: str | None = None,
    default_live_tail: bool = False,
    is_terminal: bool = False,
    full_page_url: str | None = None,
) -> None:
    """Render scheduler explainability summary and execution log tail.

    Args:
        explain_report: Optional SchedulingDecisionReport from ExplainJobQuery.
        explain_error: Optional error message if explainability failed.
        logs: LogChunk list from GetLogsQuery.
        logs_error: Optional error message if log retrieval failed.
        show_explainability: Whether to display the Scheduler Explainability
            section (omitted once a job is running or terminal).
        pipeline: Optional CQRS `ExecutionPipeline` for live log polling.
        identity: Optional authenticated operator `Identity`.
        job_id: Optional job identifier for live log tailing.
        default_live_tail: Whether live-tail polling starts enabled.
        is_terminal: Whether the job is in a terminal state (hides Live Tail).
        full_page_url: Optional URL to open the dedicated live log page.

    Notes/Architectural Intent:
        Hides pre-dispatch queue/slot explainability once a job has moved past
        pending/blocked states so operators see only relevant execution details.
    """
    if show_explainability:
        ui.label("Scheduler Explainability").classes("text-sm font-semibold mt-4")
        if explain_report is not None:
            ui.label(explain_report.summary).classes("text-sm text-slate-100 mt-1")
            render_kv_strip(
                [
                    (
                        "Queue Position",
                        f"{explain_report.queue_position}/{explain_report.queue_total}",
                    ),
                    (
                        "Slots",
                        f"{explain_report.available_slots}/{explain_report.total_slots}",
                    ),
                    ("Required", explain_report.required_slots),
                ],
                extra_classes="mt-1",
                label_classes="text-slate-400",
                value_classes="text-slate-200 font-semibold",
                ui_mod=ui,
            )
        else:
            ui.label(f"Explainability unavailable: {explain_error}").classes(
                "text-xs text-slate-300 mt-1"
            )

    render_live_log_viewer(
        logs,
        logs_error,
        pipeline=pipeline,
        identity=identity,
        job_id=job_id,
        default_live_tail=default_live_tail,
        is_terminal=is_terminal,
        full_page_url=full_page_url,
    )


def _clear_active_drawer(drawer_state: DrawerUIState | None, drawer: Any) -> None:
    if (
        drawer_state is not None
        and drawer_state.active is not None
        and drawer_state.active.dialog is drawer
    ):
        drawer_state.active = None


def _close_drawer(drawer_state: DrawerUIState | None, drawer: Any) -> None:
    _clear_active_drawer(drawer_state, drawer)
    drawer.close()


__all__ = [
    "_clear_active_drawer",
    "_close_drawer",
    "_fmt_ts",
    "render_drawer_dag_links",
    "render_drawer_explain_and_logs",
    "render_drawer_run_timeline",
    "render_drawer_state_timeline",
]
