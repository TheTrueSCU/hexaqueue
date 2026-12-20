"""Paginated History Explorer view package for searching older runs and jobs.

Notes/Architectural Intent:
    Re-exports the public History Explorer API from the modularized submodules
    (``analytics``, ``tables``, ``section``) so existing callers retain a single
    stable import surface.
"""

from __future__ import annotations

from hexaqueue_dashboard.adapters.ui.history_view.analytics import (
    build_history_duration_histogram_svg,
    build_history_outcome_svg,
    compute_history_analytics,
)
from hexaqueue_dashboard.adapters.ui.history_view.section import render_history_section
from hexaqueue_dashboard.adapters.ui.history_view.tables import (
    HISTORY_JOB_COLUMNS,
    HISTORY_RUN_COLUMNS,
    build_history_run_rows,
    filter_history_runs,
    paginate_history_items,
)

__all__ = [
    "build_history_duration_histogram_svg",
    "build_history_outcome_svg",
    "build_history_run_rows",
    "compute_history_analytics",
    "filter_history_runs",
    "HISTORY_JOB_COLUMNS",
    "HISTORY_RUN_COLUMNS",
    "paginate_history_items",
    "render_history_section",
]
