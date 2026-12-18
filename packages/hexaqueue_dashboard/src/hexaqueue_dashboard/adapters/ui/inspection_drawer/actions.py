"""CQRS lifecycle action dispatchers and cancel confirmation dialogs."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import (
    dispatch_command,
)
from nicegui import ui

from hexaqueue_core.domain.cqrs import (
    CancelGroupCommand,
    CancelJobCommand,
    CancelRunCommand,
    HoldJobCommand,
    ReleaseJobCommand,
    RerunJobCommand,
    RerunRunCommand,
)
from hexaqueue_core.domain.dag import DependencySpec, JobDagEngine
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_dashboard.adapters.ui.status import (
    TERMINAL_DISPLAY_STATES,
    resolve_job_display_status,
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
    failed_only: bool = False,
    group_path: Sequence[str] = (),
) -> None:
    """Dispatch Hold, Release, Cancel, or Rerun actions through CQRS.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        action: Action name (``hold``, ``release``, ``cancel_run``, ``cancel_group``,
            ``cancel_job``, ``rerun_job``, ``rerun_run``).
        target_id: Target job or run identifier.
        on_mutated: Optional async callback invoked after successful mutation.
        cascade: When cancelling a job, also cancel transitive downstream dependents.
        failed_only: When rerunning a run, re-enqueue only failed/cancelled/blocked jobs.
        group_path: Hierarchical group path prefix segments for ``cancel_group``.
    """
    is_admin = "admin" in identity.roles
    cmd: (
        HoldJobCommand
        | ReleaseJobCommand
        | CancelJobCommand
        | CancelGroupCommand
        | CancelRunCommand
        | RerunJobCommand
        | RerunRunCommand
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
    elif action == "rerun_job":
        cmd = RerunJobCommand(
            job_id=target_id, user_id=identity.user_id, elevate=is_admin
        )
    elif action == "rerun_run":
        cmd = RerunRunCommand(
            run_id=target_id,
            failed_only=failed_only,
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


__all__ = [
    "_count_non_terminal_downstream_dependents",
    "dispatch_lifecycle_action",
    "open_cancel_group_dialog",
    "open_cancel_job_dialog",
    "open_cancel_run_dialog",
    "request_job_cancellation",
]
