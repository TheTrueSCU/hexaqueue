"""History Explorer filtering, pagination, row builders, and table renderers.

Notes/Architectural Intent:
    Isolates historical table rendering and filtering (runs and jobs) from the
    top-level scope switcher and analytics SVGs so each tab module stays compact
    and easy to test independently.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_ui.adapters.nicegui import (
    build_mobile_card_slot,
    create_responsive_table,
)
from nicegui import ui

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_dashboard.adapters.ui.history_view.analytics import (
    _render_history_analytics,
)
from hexaqueue_dashboard.adapters.ui.inspection_drawer import (
    open_job_inspection_drawer,
    open_run_inspection_drawer,
)
from hexaqueue_dashboard.adapters.ui.jobs_table import build_job_rows, filter_jobs
from hexaqueue_dashboard.adapters.ui.state import DrawerUIState, HistoryUIState
from hexaqueue_dashboard.adapters.ui.status import (
    STATUS_BADGE_COLORS,
    matches_status_filter,
    resolve_run_display_status,
)
from hexaqueue_server.domain.models import RunStatusReport

HISTORY_JOB_COLUMNS: list[dict[str, object]] = [
    {"name": "job_id", "label": "Job ID", "field": "job_id", "align": "left"},
    {"name": "run_id", "label": "Run ID", "field": "run_id", "align": "left"},
    {"name": "name", "label": "Name", "field": "name", "align": "left"},
    {"name": "owner", "label": "Owner", "field": "owner", "align": "left"},
    {"name": "status", "label": "Status", "field": "status", "align": "center"},
    {"name": "updated_at", "label": "Updated", "field": "updated_at", "align": "left"},
]

HISTORY_RUN_COLUMNS: list[dict[str, object]] = [
    {"name": "run_id", "label": "Run ID", "field": "run_id", "align": "left"},
    {"name": "name", "label": "Name", "field": "name", "align": "left"},
    {"name": "owner", "label": "Owner", "field": "owner", "align": "left"},
    {"name": "status", "label": "Status", "field": "status", "align": "center"},
    {"name": "progress", "label": "Jobs", "field": "progress", "align": "center"},
    {"name": "updated_at", "label": "Updated", "field": "updated_at", "align": "left"},
]

_STATUS_BADGE_SLOT = """
<q-td :props="props">
    <q-badge
        :style="{ backgroundColor: props.row.badge_bg, color: '#ffffff', fontWeight: 700 }"
        class="px-2 py-1 text-xs rounded"
    >
        {{ props.row.status }}
    </q-badge>
</q-td>
"""


def paginate_history_items[T](
    items: list[T],
    page: int,
    page_size: int,
) -> tuple[list[T], int, int]:
    """Return a single page slice, total pages, and clamped 1-based page index.

    Args:
        items: Full filtered sequence of items.
        page: Requested 1-based page number.
        page_size: Maximum items per page.

    Returns:
        Tuple of ``(page_items, total_pages, clamped_page)``.
    """
    safe_size = max(1, page_size)
    total_pages = max(1, (len(items) + safe_size - 1) // safe_size)
    clamped = max(1, min(page, total_pages))
    start = (clamped - 1) * safe_size
    return items[start : start + safe_size], total_pages, clamped


def _within_date_bounds(ts: Any, date_from: str, date_to: str) -> bool:
    if not date_from and not date_to:
        return True
    day_str = ts.strftime("%Y-%m-%d") if hasattr(ts, "strftime") else str(ts or "")[:10]
    if date_from and day_str < date_from:
        return False
    return not (date_to and day_str > date_to)


def filter_history_runs(
    runs: list[RunStatusReport],
    *,
    search_text: str = "",
    status_filter: str = "ALL",
    owner_filter: str = "ALL",
    date_from: str = "",
    date_to: str = "",
) -> list[RunStatusReport]:
    """Filter RunStatusReport records by substring search, status, owner, and date range.

    Args:
        runs: Source RunStatusReport list.
        search_text: Case-insensitive substring matched against run ID or name.
        status_filter: Target run display status or ``ALL``.
        owner_filter: Exact owner identifier or ``ALL``.
        date_from: Optional inclusive start date (``YYYY-MM-DD``).
        date_to: Optional inclusive end date (``YYYY-MM-DD``).

    Returns:
        Filtered list of RunStatusReport instances sorted newest-first.
    """
    needle = search_text.strip().casefold()
    target_status = status_filter.strip().upper()
    target_owner = owner_filter.strip()
    matched: list[RunStatusReport] = []
    for run in runs:
        if target_owner and target_owner.upper() != "ALL" and run.owner != target_owner:
            continue
        run_status = resolve_run_display_status(run)
        if not matches_status_filter(run_status, target_status):
            continue
        if not _within_date_bounds(run.updated_at, date_from, date_to):
            continue
        if (
            needle
            and needle not in f"{run.run_id} {run.name or ''} {run.owner}".casefold()
        ):
            continue
        matched.append(run)
    return sorted(matched, key=lambda r: str(r.updated_at or ""), reverse=True)


def build_history_run_rows(runs: list[RunStatusReport]) -> list[dict[str, object]]:
    """Transform RunStatusReport records into History Explorer table rows.

    Args:
        runs: Filtered and paginated RunStatusReport list.

    Returns:
        List of row dictionaries for NiceGUI ``ui.table``.
    """
    rows: list[dict[str, object]] = []
    for run in runs:
        run_status = resolve_run_display_status(run)
        updated_str = (
            run.updated_at.strftime("%Y-%m-%d %H:%M:%S UTC")
            if hasattr(run.updated_at, "strftime")
            else str(run.updated_at or "")
        )
        rows.append(
            {
                "run_id": run.run_id,
                "name": run.name or run.run_id,
                "owner": run.owner,
                "status": run_status,
                "badge_bg": STATUS_BADGE_COLORS.get(run_status, "#374151"),
                "progress": f"{run.completed_jobs}/{run.total_jobs}",
                "updated_at": updated_str,
            }
        )
    return rows


def _extract_clicked_row(ev: object) -> dict[str, Any]:
    args = getattr(ev, "args", None)
    if isinstance(args, (list, tuple)) and len(args) >= 2 and isinstance(args[1], dict):
        return args[1]
    return {}


def _render_history_runs_table(
    pipeline: ExecutionPipeline,
    identity: Identity,
    runs: list[RunStatusReport],
    jobs: list[JobSpec],
    history_state: HistoryUIState,
    drawer_state: DrawerUIState | None,
    *,
    on_mutated: Callable[[], Awaitable[None]] | None,
    on_filter_run: Callable[[str], None] | None,
) -> tuple[int, int, int]:
    """Render filtered, paginated historical runs table with analytics strip."""
    filtered_runs = filter_history_runs(
        runs,
        search_text=history_state.search,
        status_filter=history_state.status,
        owner_filter=history_state.owner,
        date_from=history_state.date_from,
        date_to=history_state.date_to,
    )
    _render_history_analytics(filtered_runs, is_runs=True)
    page_runs, total_pages, clamped_page = paginate_history_items(
        filtered_runs, history_state.page, history_state.page_size
    )
    history_state.page = clamped_page
    run_badge_html = (
        "<q-badge :style=\"{ backgroundColor: props.row.badge_bg, color: '#ffffff', fontWeight: 700 }\" "
        'class="px-2 py-1 text-xs rounded">{{ props.row.status }}</q-badge>'
    )
    run_card_slot = build_mobile_card_slot(
        title_expr="props.row.name || props.row.run_id",
        subtitle_expr="props.row.run_id",
        badge_html=run_badge_html,
        clickable_row=True,
        exclude_fields=("run_id", "name", "status"),
    )
    table = create_responsive_table(
        columns=HISTORY_RUN_COLUMNS,
        rows=build_history_run_rows(page_runs),
        row_key="run_id",
        secondary_columns=("owner", "updated_at"),
        mobile_card_slot=run_card_slot,
        ui_mod=ui,
    )
    table.add_slot("body-cell-status", _STATUS_BADGE_SLOT)
    runs_by_id = {r.run_id: r for r in runs}

    async def _on_run_click(ev: object) -> None:
        row = _extract_clicked_row(ev)
        run_report = runs_by_id.get(str(row.get("run_id", "")))
        if run_report is not None:
            await open_run_inspection_drawer(
                pipeline,
                identity,
                run_report,
                jobs,
                on_mutated=on_mutated,
                on_filter_run=on_filter_run,
                drawer_state=drawer_state,
            )

    table.on("rowClick", _on_run_click)
    return len(filtered_runs), total_pages, clamped_page


def _render_history_jobs_table(
    pipeline: ExecutionPipeline,
    identity: Identity,
    runs: list[RunStatusReport],
    jobs: list[JobSpec],
    history_state: HistoryUIState,
    drawer_state: DrawerUIState | None,
    *,
    on_mutated: Callable[[], Awaitable[None]] | None,
    on_filter_run: Callable[[str], None] | None,
) -> tuple[int, int, int]:
    """Render filtered, paginated historical jobs table with analytics strip."""
    filtered_jobs = sorted(
        [
            j
            for j in filter_jobs(
                jobs,
                search_text=history_state.search,
                status_filter=history_state.status,
                owner_filter=history_state.owner,
            )
            if _within_date_bounds(
                j.updated_at, history_state.date_from, history_state.date_to
            )
        ],
        key=lambda j: str(j.updated_at or ""),
        reverse=True,
    )
    _render_history_analytics(filtered_jobs, is_runs=False)
    page_jobs, total_pages, clamped_page = paginate_history_items(
        filtered_jobs, history_state.page, history_state.page_size
    )
    history_state.page = clamped_page
    job_badge_html = (
        "<q-badge :style=\"{ backgroundColor: props.row.badge_bg, color: '#ffffff', fontWeight: 700 }\" "
        'class="px-2 py-1 text-xs rounded">{{ props.row.status }}</q-badge>'
    )
    job_card_slot = build_mobile_card_slot(
        title_expr="props.row.name || props.row.job_id",
        subtitle_expr="props.row.job_id",
        badge_html=job_badge_html,
        clickable_row=True,
        exclude_fields=("job_id", "name", "status"),
    )
    table = create_responsive_table(
        columns=HISTORY_JOB_COLUMNS,
        rows=build_job_rows(page_jobs),
        row_key="job_id",
        secondary_columns=("run_id", "owner", "updated_at"),
        mobile_card_slot=job_card_slot,
        ui_mod=ui,
    )
    table.add_slot("body-cell-status", _STATUS_BADGE_SLOT)
    jobs_by_id = {j.id: j for j in jobs}
    runs_by_id = {r.run_id: r for r in runs}

    async def _on_job_click(ev: object) -> None:
        row = _extract_clicked_row(ev)
        job = jobs_by_id.get(str(row.get("job_id", "")))
        if job is not None:
            await open_job_inspection_drawer(
                pipeline,
                identity,
                job,
                run_report=runs_by_id.get(job.run_id),
                all_jobs=jobs,
                on_mutated=on_mutated,
                on_filter_run=on_filter_run,
                drawer_state=drawer_state,
            )

    table.on("rowClick", _on_job_click)
    return len(filtered_jobs), total_pages, clamped_page


__all__ = [
    "_render_history_jobs_table",
    "_render_history_runs_table",
    "_within_date_bounds",
    "build_history_run_rows",
    "filter_history_runs",
    "HISTORY_JOB_COLUMNS",
    "HISTORY_RUN_COLUMNS",
    "paginate_history_items",
]
