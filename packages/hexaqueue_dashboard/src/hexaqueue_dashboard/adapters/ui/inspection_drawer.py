"""Unified slide-over inspection drawer and CQRS lifecycle action helpers.

Notes/Architectural Intent:
    Provides polymorphic Run and Job inspection overlays (ExplainJobQuery,
    GetLogsQuery, DAG parent/child navigation, and Hold/Release/Kill/Cancel Run)
    routed strictly through `ExecutionPipeline` without deep page navigation.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Awaitable, Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import dispatch_command, dispatch_query
from nicegui import ui

from hexaqueue_core.domain.cqrs import (
    CancelGroupCommand,
    CancelJobCommand,
    CancelRunCommand,
    ExplainJobQuery,
    GetLogsQuery,
    HoldJobCommand,
    ReleaseJobCommand,
)
from hexaqueue_core.domain.dag import DependencySpec, JobDagEngine
from hexaqueue_core.domain.explainability import SchedulingDecisionReport
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_dashboard.adapters.ui.components import render_kv_strip
from hexaqueue_dashboard.adapters.ui.logs_view import render_live_log_viewer
from hexaqueue_dashboard.adapters.ui.state import ActiveDrawerState, DrawerUIState
from hexaqueue_dashboard.adapters.ui.status import (
    STATUS_BADGE_COLORS,
    TERMINAL_DISPLAY_STATES,
    resolve_group_display_status,
    resolve_job_display_status,
    resolve_run_display_status,
)
from hexaqueue_server.domain.models import RunStatusReport


async def dispatch_lifecycle_action(
    pipeline: ExecutionPipeline,
    identity: Identity,
    action: str,
    target_id: str,
    on_mutated: Callable[[], Awaitable[None]] | None = None,
    *,
    cascade: bool = False,
    group_path: Sequence[str] = (),
) -> None:
    """Dispatch Hold, Release, Cancel Job, Cancel Group, or Cancel Run through CQRS.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        action: Action name (``hold``, ``release``, ``cancel_run``, ``cancel_group``,
            ``cancel_job``).
        target_id: Target job or run identifier.
        on_mutated: Optional async callback invoked after successful mutation.
        cascade: When cancelling a job, also cancel transitive downstream dependents.
        group_path: Hierarchical group path prefix segments for ``cancel_group``.
    """
    is_admin = "admin" in identity.roles
    cmd: (
        HoldJobCommand
        | ReleaseJobCommand
        | CancelJobCommand
        | CancelGroupCommand
        | CancelRunCommand
    )
    if action == "hold":
        cmd = HoldJobCommand(
            job_id=target_id, user_id=identity.user_id, elevate=is_admin
        )
    elif action == "release":
        cmd = ReleaseJobCommand(
            job_id=target_id, user_id=identity.user_id, elevate=is_admin
        )
    elif action == "cancel_run":
        cmd = CancelRunCommand(
            run_id=target_id, user_id=identity.user_id, elevate=is_admin
        )
    elif action == "cancel_group":
        cmd = CancelGroupCommand(
            run_id=target_id,
            group_path=tuple(group_path),
            user_id=identity.user_id,
            elevate=is_admin,
        )
    else:
        cmd = CancelJobCommand(
            job_id=target_id,
            cascade=cascade,
            user_id=identity.user_id,
            elevate=is_admin,
        )

    try:
        await dispatch_command(pipeline, cmd)
        ui.notify(f"Action '{action}' succeeded for {target_id}", type="positive")
        if on_mutated is not None:
            await on_mutated()
        else:
            ui.navigate.reload()
    except Exception as exc:
        ui.notify(f"Action '{action}' failed: {exc}", type="negative")


def _count_non_terminal_downstream_dependents(
    job_id: str,
    run_report: RunStatusReport | None,
    all_jobs: list[JobSpec] | None,
) -> int:
    """Count active/pending downstream DAG dependents that cascade cancel would stop."""
    if run_report is None or not run_report.dependencies:
        return 0
    dep_specs = {
        child_id: [DependencySpec(parent_job_id=pid) for pid in parents]
        for child_id, parents in run_report.dependencies.items()
    }
    downstream_ids = JobDagEngine(dependencies=dep_specs).get_downstream_dependents(
        {job_id}
    )
    if not downstream_ids:
        return 0
    if all_jobs is None:
        return len(downstream_ids)
    jobs_by_id = {job.id: job for job in all_jobs}
    return sum(
        1
        for dep_id in downstream_ids
        if dep_id in jobs_by_id
        and resolve_job_display_status(jobs_by_id[dep_id])
        not in TERMINAL_DISPLAY_STATES
    )


def open_cancel_group_dialog(
    run_id: str,
    group_path: Sequence[str],
    active_count: int,
    on_confirm: Callable[[], Awaitable[None]],
) -> None:
    """Open an accessible confirmation dialog before cancelling a hierarchical group.

    Args:
        run_id: Parent pipeline run identifier.
        group_path: Hierarchical group path prefix segments to cancel.
        active_count: Count of non-terminal jobs within the group subtree.
        on_confirm: Async callback executed when operator confirms cancellation.
    """
    group_label = "/".join(group_path)
    with (
        ui.dialog() as dialog,
        ui.card().classes("p-4 sm:p-6 w-full sm:w-96 max-w-[100vw]"),
    ):
        ui.label(f"Cancel Group {group_label}?").classes("text-lg font-bold")
        ui.label(
            f"{active_count} active/pending job(s) under '{group_label}' in run "
            f"{run_id} will be terminated. Sibling groups will keep running."
        ).classes("text-sm text-slate-300 mt-1 mb-4")
        with ui.row().classes("w-full justify-end gap-2"):
            ui.button("Dismiss", on_click=dialog.close).props(
                'flat color="grey-3" aria-label="Dismiss cancel group dialog"'
            )

            async def _confirm() -> None:
                dialog.close()
                await on_confirm()

            ui.button(
                "Confirm Cancel Group",
                on_click=_confirm,
                color="negative",
                icon="stop_circle",
            ).props(f'aria-label="Confirm cancel group {group_label}"')
    dialog.open()


def open_cancel_job_dialog(
    job_id: str,
    downstream_count: int,
    on_confirm: Callable[[bool], Awaitable[None]],
) -> None:
    """Open an accessible confirmation dialog for cancelling a job with dependents.

    Args:
        job_id: Target job identifier.
        downstream_count: Number of active downstream DAG dependents.
        on_confirm: Async callback receiving ``cascade`` boolean decision.

    Notes/Architectural Intent:
        Surfaces transitive downstream DAG impact prior to cancellation and
        offers an accessible switch to cancel both the job and dependents or
        only the target job.
    """
    cascade_state = {"value": True}
    with (
        ui.dialog() as dialog,
        ui.card().classes("p-4 sm:p-6 w-full sm:w-96 max-w-[100vw]"),
    ):
        ui.label(f"Cancel Job {job_id}?").classes("text-lg font-bold")
        ui.label(
            f"{downstream_count} active downstream dependent job(s) depend on '{job_id}'."
        ).classes("text-sm text-slate-300 mt-1 mb-3")
        cascade_switch = ui.switch(
            text=f"Cancel Job + {downstream_count} Downstream Dependents",
            value=True,
            on_change=lambda ev: cascade_state.__setitem__(
                "value", bool(getattr(ev, "value", True))
            ),
        ).props('aria-label="Cancel job and downstream dependents"')
        with ui.row().classes("w-full justify-end gap-2 mt-4"):
            ui.button("Dismiss", on_click=dialog.close).props(
                'flat color="grey-3" aria-label="Dismiss cancel job dialog"'
            )

            async def _confirm() -> None:
                raw_value = getattr(cascade_switch, "value", None)
                cascade = (
                    raw_value if isinstance(raw_value, bool) else cascade_state["value"]
                )
                dialog.close()
                await on_confirm(cascade)

            ui.button(
                "Confirm Cancel Job",
                on_click=_confirm,
                color="negative",
                icon="cancel",
            ).props(f'aria-label="Confirm cancel job {job_id}"')
    dialog.open()


async def request_job_cancellation(
    pipeline: ExecutionPipeline,
    identity: Identity,
    job_id: str,
    *,
    run_report: RunStatusReport | None = None,
    all_jobs: list[JobSpec] | None = None,
    on_mutated: Callable[[], Awaitable[None]] | None = None,
    close_drawer: Callable[[], None] | None = None,
) -> None:
    """Cancel a job directly or open a cascade confirmation dialog if dependents exist.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        job_id: Target job identifier.
        run_report: Optional parent RunStatusReport containing DAG edges.
        all_jobs: Optional job list used to exclude already terminal dependents.
        on_mutated: Optional async callback invoked after cancellation.
        close_drawer: Optional callback invoked to close an active slide-over first.
    """
    downstream_count = _count_non_terminal_downstream_dependents(
        job_id, run_report, all_jobs
    )
    if close_drawer is not None:
        close_drawer()
    if downstream_count > 0:
        open_cancel_job_dialog(
            job_id,
            downstream_count,
            lambda cascade: dispatch_lifecycle_action(
                pipeline,
                identity,
                "cancel_job",
                job_id,
                on_mutated,
                cascade=cascade,
            ),
        )
        return
    await dispatch_lifecycle_action(
        pipeline, identity, "cancel_job", job_id, on_mutated
    )


def open_cancel_run_dialog(
    run_id: str,
    on_confirm: Callable[[], Awaitable[None]],
) -> None:
    """Open an accessible confirmation dialog before cancelling an entire run.

    Args:
        run_id: Target pipeline run identifier.
        on_confirm: Async callback executed when operator confirms cancellation.
    """
    with (
        ui.dialog() as dialog,
        ui.card().classes("p-4 sm:p-6 w-full sm:w-96 max-w-[100vw]"),
    ):
        ui.label(f"Cancel Run {run_id}?").classes("text-lg font-bold")
        ui.label(
            "All pending and running jobs in this run will be terminated."
        ).classes("text-sm text-slate-300 mt-1 mb-4")
        with ui.row().classes("w-full justify-end gap-2"):
            ui.button("Dismiss", on_click=dialog.close).props(
                'flat color="grey-3" aria-label="Dismiss cancel run dialog"'
            )

            async def _confirm() -> None:
                dialog.close()
                await on_confirm()

            ui.button(
                "Confirm Cancel Run",
                on_click=_confirm,
                color="negative",
                icon="stop_circle",
            ).props(f'aria-label="Confirm cancel run {run_id}"')
    dialog.open()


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


@dataclass(frozen=True)
class DurationStats:
    """Aggregate summary statistics for a sequence of durations in seconds.

    Args:
        count: Number of duration samples included.
        min_seconds: Minimum observed duration, or ``None`` if empty.
        avg_seconds: Arithmetic mean duration, or ``None`` if empty.
        median_seconds: Median (p50) duration, or ``None`` if empty.
        p95_seconds: 95th percentile duration (linear interpolation), or ``None``.
        max_seconds: Maximum observed duration, or ``None`` if empty.
    """

    count: int
    min_seconds: float | None = None
    avg_seconds: float | None = None
    median_seconds: float | None = None
    p95_seconds: float | None = None
    max_seconds: float | None = None


@dataclass(frozen=True)
class JobsSummaryStats:
    """Aggregate job status counts and pending/run duration distributions.

    Args:
        total: Total number of jobs evaluated.
        completed: Count of completed/succeeded jobs.
        running: Count of actively executing jobs (running/cleanup/provisioning).
        pending: Count of queued/submitted/held jobs awaiting dispatch.
        failed: Count of failed/timed-out/blocked jobs.
        cancelled: Count of cancelled/preempted jobs.
        active: Combined count of non-terminal running + pending jobs.
        elapsed_seconds: Wall-clock span across job creation and updates.
        pending_time: Distribution of queue wait times (``created_at`` -> ``running_at``/``now``).
        run_time: Distribution of execution durations (``running_at`` -> ``completed_at``/``now``).
    """

    total: int
    completed: int
    running: int
    pending: int
    failed: int
    cancelled: int
    active: int
    elapsed_seconds: float
    pending_time: DurationStats
    run_time: DurationStats


def _as_utc(ts: datetime | None) -> datetime | None:
    """Normalize optional naive or timezone-aware datetime to UTC."""
    if ts is None:
        return None
    if ts.tzinfo is None:
        return ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def _compute_duration_stats(samples: Sequence[float]) -> DurationStats:
    """Compute min, avg, median, p95, and max over duration samples in seconds."""
    if not samples:
        return DurationStats(count=0)
    ordered = sorted(samples)
    n = len(ordered)
    p95_idx = 0.95 * (n - 1)
    lo = math.floor(p95_idx)
    hi = math.ceil(p95_idx)
    p95 = ordered[lo] + (ordered[hi] - ordered[lo]) * (p95_idx - lo)
    return DurationStats(
        count=n,
        min_seconds=ordered[0],
        avg_seconds=sum(ordered) / n,
        median_seconds=float(statistics.median(ordered)),
        p95_seconds=p95,
        max_seconds=ordered[-1],
    )


def _fmt_duration(seconds: float | None) -> str:
    """Format an optional duration in seconds into a compact human-readable label."""
    if seconds is None:
        return "—"
    if seconds < 60.0:
        return f"{seconds:.1f}s"
    total_secs = round(seconds)
    if total_secs < 3600:
        mins, secs = divmod(total_secs, 60)
        return f"{mins}m {secs}s"
    hours, rem = divmod(total_secs, 3600)
    mins = rem // 60
    return f"{hours}h {mins}m"


_STATUS_BUCKET_MAP: dict[str, str] = {
    "COMPLETED": "completed",
    "SUCCEEDED": "completed",
    "FAILED": "failed",
    "TIMED_OUT": "failed",
    "BLOCKED": "failed",
    "PARTIALLY_FAILED": "failed",
    "RUNNING": "running",
    "CLEANUP": "running",
    "PROVISIONING": "running",
    "CANCELLED": "cancelled",
    "PREEMPTED": "cancelled",
}

_WAITING_STATES = frozenset(
    {
        JobState.SUBMITTED,
        JobState.BLOCKED,
        JobState.PENDING,
        JobState.PROVISIONING,
    }
)
_EXECUTING_STATES = frozenset({JobState.RUNNING, JobState.CLEANUP})


def _extract_job_durations(
    job: JobSpec,
    ref_now: datetime,
) -> tuple[datetime | None, datetime | None, float | None, float | None]:
    """Extract earliest/latest timestamps plus optional pending and run seconds."""
    created = _as_utc(getattr(job, "created_at", None))
    running_at = _as_utc(getattr(job, "running_at", None))
    completed_at = _as_utc(getattr(job, "completed_at", None))
    updated = _as_utc(getattr(job, "updated_at", None))

    candidates = [
        t for t in (updated, completed_at, running_at, created) if t is not None
    ]
    latest = max(candidates) if candidates else None

    pending_sec: float | None = None
    if created is not None:
        if running_at is not None:
            pending_sec = max(0.0, (running_at - created).total_seconds())
        elif job.state in _WAITING_STATES:
            pending_sec = max(0.0, (ref_now - created).total_seconds())

    run_sec: float | None = None
    if running_at is not None:
        if completed_at is not None:
            run_sec = max(0.0, (completed_at - running_at).total_seconds())
        elif job.state in _EXECUTING_STATES:
            run_sec = max(0.0, (ref_now - running_at).total_seconds())

    return created, latest, pending_sec, run_sec


def _compute_jobs_stats(
    jobs: Sequence[JobSpec],
    now: datetime | None = None,
) -> JobsSummaryStats:
    """Compute aggregate status counts and pending/run duration stats for jobs.

    Args:
        jobs: Sequence of JobSpec instances for a Run or Job Group.
        now: Optional UTC reference timestamp for in-flight pending/running jobs.

    Returns:
        ``JobsSummaryStats`` containing status counts and ``DurationStats`` for
        pending queue wait and active/completed execution run time.

    Notes/Architectural Intent:
        Shared pure-function helper backing both the Run and Job Group slide-over
        summary cards so metrics stay identical across views and easy to unit test.
    """
    ref_now = _as_utc(now) or datetime.now(UTC)
    counts = {
        "completed": 0,
        "failed": 0,
        "running": 0,
        "pending": 0,
        "cancelled": 0,
    }
    pending_samples: list[float] = []
    run_samples: list[float] = []
    created_times: list[datetime] = []
    latest_times: list[datetime] = []

    for job in jobs:
        bucket = _STATUS_BUCKET_MAP.get(resolve_job_display_status(job), "pending")
        counts[bucket] += 1
        created, latest, pending_sec, run_sec = _extract_job_durations(job, ref_now)
        if created is not None:
            created_times.append(created)
        if latest is not None:
            latest_times.append(latest)
        if pending_sec is not None:
            pending_samples.append(pending_sec)
        if run_sec is not None:
            run_samples.append(run_sec)

    elapsed_seconds = (
        max(0.0, (max(latest_times) - min(created_times)).total_seconds())
        if created_times and latest_times
        else 0.0
    )

    return JobsSummaryStats(
        total=len(jobs),
        completed=counts["completed"],
        running=counts["running"],
        pending=counts["pending"],
        failed=counts["failed"],
        cancelled=counts["cancelled"],
        active=counts["running"] + counts["pending"],
        elapsed_seconds=elapsed_seconds,
        pending_time=_compute_duration_stats(pending_samples),
        run_time=_compute_duration_stats(run_samples),
    )


def _render_duration_line(label: str, stats: DurationStats) -> None:
    """Render a high-contrast duration distribution summary line."""
    if stats.count == 0:
        summary = "no samples"
    else:
        summary = (
            f"min {_fmt_duration(stats.min_seconds)} | "
            f"avg {_fmt_duration(stats.avg_seconds)} | "
            f"med {_fmt_duration(stats.median_seconds)} | "
            f"p95 {_fmt_duration(stats.p95_seconds)} | "
            f"max {_fmt_duration(stats.max_seconds)} "
            f"(n={stats.count})"
        )
    ui.label(f"{label}: {summary}").classes("font-mono text-xs text-slate-100 mt-1")


def _render_jobs_stats_card(stats: JobsSummaryStats) -> None:
    """Render shared WCAG 2.1 AA high-contrast summary card for Run/Group drawers."""
    with ui.card().classes(
        "w-full bg-slate-800 border border-slate-600 rounded-lg p-3 mt-3"
    ):
        ui.label(f"Job Status & Timing Summary (Total: {stats.total})").classes(
            "text-xs font-semibold uppercase tracking-wide text-slate-200"
        )
        pills = [
            ("Completed", stats.completed, STATUS_BADGE_COLORS["COMPLETED"]),
            ("Running", stats.running, STATUS_BADGE_COLORS["RUNNING"]),
            ("Pending", stats.pending, STATUS_BADGE_COLORS["PENDING"]),
            ("Failed", stats.failed, STATUS_BADGE_COLORS["FAILED"]),
            ("Cancelled", stats.cancelled, STATUS_BADGE_COLORS["CANCELLED"]),
        ]
        with ui.row().classes("w-full flex-wrap gap-1.5 mt-2"):
            for pill_label, count, bg_hex in pills:
                ui.html(
                    f'<span style="display:inline-block;padding:2px 8px;'
                    f"border-radius:4px;font-size:0.75rem;font-weight:700;"
                    f'background-color:{bg_hex};color:#ffffff;">'
                    f"{pill_label}: {count}</span>",
                    sanitize=False,
                )
        _render_duration_line("Pending Time", stats.pending_time)
        _render_duration_line("Run Time", stats.run_time)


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
        ui.dialog().props(
            'position=right full-height :maximized="$q.screen.lt.sm"'
        ) as drawer,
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
        ui.dialog().props(
            'position=right full-height :maximized="$q.screen.lt.sm"'
        ) as drawer,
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
        ui.dialog().props(
            'position=right full-height :maximized="$q.screen.lt.sm"'
        ) as drawer,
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
    "_compute_jobs_stats",
    "dispatch_lifecycle_action",
    "DurationStats",
    "JobsSummaryStats",
    "open_cancel_group_dialog",
    "open_cancel_job_dialog",
    "open_cancel_run_dialog",
    "open_group_inspection_drawer",
    "open_job_inspection_drawer",
    "open_run_inspection_drawer",
    "refresh_active_drawer",
    "render_drawer_dag_links",
    "render_drawer_explain_and_logs",
    "render_drawer_run_timeline",
    "render_drawer_state_timeline",
    "request_job_cancellation",
]
