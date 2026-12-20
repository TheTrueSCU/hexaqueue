"""History Explorer controls bar and tab dispatcher.

Notes/Architectural Intent:
    Coordinates scope switching across the Jobs, Runs, Timeline, and Flow
    Metrics sub-tabs while keeping filter controls permission-gated (owner
    dropdown shown only to multi-tenant read roles).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import action_group_row, toolbar_row
from nicegui import ui

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_dashboard.adapters.ui.flow_metrics_view import render_flow_metrics_tab
from hexaqueue_dashboard.adapters.ui.history_timeline import (
    render_history_timeline_tab,
    timeline_default_date_window,
)
from hexaqueue_dashboard.adapters.ui.history_view.tables import (
    _render_history_jobs_table,
    _render_history_runs_table,
    _within_date_bounds,
)
from hexaqueue_dashboard.adapters.ui.jobs_table import filter_jobs
from hexaqueue_dashboard.adapters.ui.state import DrawerUIState, HistoryUIState
from hexaqueue_dashboard.adapters.ui.status import (
    JOB_STATUS_FILTER_OPTIONS,
    RUN_STATUS_FILTER_OPTIONS,
    matches_status_filter,
    resolve_job_display_status,
)
from hexaqueue_server.domain.models import RunStatusReport


def _render_history_controls(
    history_state: HistoryUIState,
    on_scope_change: Callable[[str], None],
    on_filter_change: Callable[[], None],
    *,
    can_filter_owners: bool = False,
    owner_options: list[str] | None = None,
) -> None:
    """Render scope toggles, search, status, owner, and date filter controls."""

    def _bind_str_field(attr: str, default: str = "") -> Callable[[object], None]:
        def _handler(ev: object) -> None:
            val = str(getattr(ev, "value", default) or default)
            if val != getattr(history_state, attr):
                setattr(history_state, attr, val)
                history_state.page = 1
                on_filter_change()

        return _handler

    with ui.row().classes("w-full items-center flex-wrap gap-3 mt-2"):
        ui.button(
            "Jobs History",
            on_click=lambda: on_scope_change("jobs"),
            color="primary" if history_state.kind == "jobs" else "grey-8",
        ).props('size="sm" aria-label="Explore jobs history"')
        ui.button(
            "Runs History",
            on_click=lambda: on_scope_change("runs"),
            color="primary" if history_state.kind == "runs" else "grey-8",
        ).props('size="sm" aria-label="Explore runs history"')
        ui.button(
            "Timeline",
            on_click=lambda: on_scope_change("timeline"),
            color="primary" if history_state.kind == "timeline" else "grey-8",
        ).props('size="sm" aria-label="Explore activity timeline Gantt"').classes(
            "max-sm:hidden"
        )
        ui.button(
            "Flow Metrics",
            on_click=lambda: on_scope_change("metrics"),
            color="primary" if history_state.kind == "metrics" else "grey-8",
        ).props('size="sm" aria-label="Explore job and worker flow metrics"')

        ui.input(
            label="History Search",
            value=history_state.search,
            placeholder="Search historical ID, run, name...",
            on_change=_bind_str_field("search"),
        ).props('clearable aria-label="Search historical jobs and runs"').classes(
            "w-72"
        )

        status_opts = (
            RUN_STATUS_FILTER_OPTIONS
            if history_state.kind == "runs"
            else JOB_STATUS_FILTER_OPTIONS
        )
        if history_state.status not in status_opts:
            history_state.status = "ALL"
        ui.select(
            options=status_opts,
            value=history_state.status,
            label="History Status",
            on_change=_bind_str_field("status", "ALL"),
        ).props('aria-label="Filter history by status"').classes("w-56")

        if can_filter_owners:
            opts = owner_options or ["ALL"]
            if history_state.owner not in opts:
                history_state.owner = "ALL"
            ui.select(
                options=opts,
                value=history_state.owner,
                label="Owner Filter",
                on_change=_bind_str_field("owner", "ALL"),
            ).props('aria-label="Filter history by owner"').classes("w-44")
        else:
            history_state.owner = "ALL"

        ui.input(
            label="From Date",
            value=history_state.date_from,
            on_change=_bind_str_field("date_from"),
        ).props('type="date" clearable aria-label="History start date"').classes("w-40")
        ui.input(
            label="To Date",
            value=history_state.date_to,
            on_change=_bind_str_field("date_to"),
        ).props('type="date" clearable aria-label="History end date"').classes("w-40")


def render_history_section(
    pipeline: ExecutionPipeline,
    identity: Identity,
    runs: list[RunStatusReport],
    jobs: list[JobSpec],
    history_state: HistoryUIState,
    drawer_state: DrawerUIState | None = None,
    *,
    on_mutated: Callable[[], Awaitable[None]] | None = None,
    on_filter_run: Callable[[str], None] | None = None,
    on_refresh: Callable[[], None] | None = None,
    is_admin_view: bool = False,
    can_filter_owners: bool = False,
) -> None:
    """Render paginated History Explorer for older runs and jobs.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        runs: Available RunStatusReport history.
        jobs: Available JobSpec history.
        history_state: HistoryUIState holding scope, search, status, owner, and page.
        drawer_state: Optional DrawerUIState for opening inspection drawers.
        on_mutated: Optional async callback invoked after lifecycle mutations.
        on_filter_run: Optional callback to filter the jobs table to a run ID.
        on_refresh: Optional callback to trigger UI refresh on pagination/filter.
        is_admin_view: When ``True``, exposes admin-scoped worker lifetime metrics.
        can_filter_owners: When ``True``, renders the owner dropdown filter.
    """
    ui.label("History Explorer").classes("text-lg font-semibold mt-4")

    def _trigger_refresh() -> None:
        if on_refresh is not None:
            on_refresh()

    def _set_scope(kind: str) -> None:
        history_state.kind = kind
        history_state.page = 1
        if (
            kind == "timeline"
            and not history_state.date_from
            and not history_state.date_to
        ):
            history_state.date_from, history_state.date_to = (
                timeline_default_date_window()
            )
        _trigger_refresh()

    if (
        history_state.kind == "timeline"
        and not history_state.date_from
        and not history_state.date_to
    ):
        history_state.date_from, history_state.date_to = timeline_default_date_window()

    owner_options = [
        "ALL",
        *sorted(
            {
                str(o)
                for o in (
                    *(r.owner for r in runs if r.owner),
                    *(j.owner for j in jobs if j.owner),
                )
            }
        ),
    ]
    _render_history_controls(
        history_state,
        _set_scope,
        lambda: _render_results(),
        can_filter_owners=can_filter_owners,
        owner_options=owner_options,
    )
    results_box = ui.column().classes("w-full")

    def _render_results() -> None:
        results_box.clear()
        with results_box:
            if history_state.kind == "metrics":
                render_flow_metrics_tab(
                    jobs,
                    history_state=history_state,
                    is_admin_view=is_admin_view,
                    on_refresh=_render_results,
                )
                return

            if history_state.kind == "timeline":
                filtered_jobs = sorted(
                    [
                        j
                        for j in filter_jobs(
                            jobs,
                            search_text=history_state.search,
                            owner_filter=history_state.owner,
                        )
                        if matches_status_filter(
                            resolve_job_display_status(j), history_state.status
                        )
                        and _within_date_bounds(
                            j.updated_at, history_state.date_from, history_state.date_to
                        )
                    ],
                    key=lambda j: str(j.created_at or ""),
                    reverse=True,
                )
                render_history_timeline_tab(
                    pipeline,
                    identity,
                    filtered_jobs,
                    jobs,
                    runs,
                    drawer_state,
                    history_state=history_state,
                    on_mutated=on_mutated,
                    on_filter_run=on_filter_run,
                    on_refresh=_render_results,
                )
                return

            if history_state.kind == "runs":
                total_count, total_pages, clamped_page = _render_history_runs_table(
                    pipeline,
                    identity,
                    runs,
                    jobs,
                    history_state,
                    drawer_state,
                    on_mutated=on_mutated,
                    on_filter_run=on_filter_run,
                )
            else:
                total_count, total_pages, clamped_page = _render_history_jobs_table(
                    pipeline,
                    identity,
                    runs,
                    jobs,
                    history_state,
                    drawer_state,
                    on_mutated=on_mutated,
                    on_filter_run=on_filter_run,
                )

            with toolbar_row("mt-3", ui_mod=ui):
                ui.label(
                    f"Page {clamped_page} of {total_pages} ({total_count} matching records)"
                ).classes("text-xs text-slate-300")
                with action_group_row(ui_mod=ui):

                    def _prev_page() -> None:
                        if history_state.page > 1:
                            history_state.page -= 1
                            _render_results()

                    def _next_page() -> None:
                        if history_state.page < total_pages:
                            history_state.page += 1
                            _render_results()

                    ui.button(
                        "Previous", on_click=_prev_page, icon="chevron_left"
                    ).props(
                        'size="sm" color="primary" aria-label="Previous history page"'
                    )
                    ui.button("Next", on_click=_next_page, icon="chevron_right").props(
                        'size="sm" color="primary" aria-label="Next history page"'
                    )

    _render_results()


__all__ = [
    "render_history_section",
]
