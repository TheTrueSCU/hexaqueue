"""Unified slide-over inspection drawer and CQRS lifecycle action helpers."""

from __future__ import annotations

from nicegui import ui

from hexaqueue_dashboard.adapters.ui.inspection_drawer.actions import (
    dispatch_lifecycle_action,
    open_cancel_group_dialog,
    open_cancel_job_dialog,
    open_cancel_run_dialog,
    request_job_cancellation,
)
from hexaqueue_dashboard.adapters.ui.inspection_drawer.job_drawer import (
    open_job_inspection_drawer,
)
from hexaqueue_dashboard.adapters.ui.inspection_drawer.run_drawer import (
    open_group_inspection_drawer,
    open_run_inspection_drawer,
    refresh_active_drawer,
)
from hexaqueue_dashboard.adapters.ui.inspection_drawer.stats import (
    DurationStats,
    JobsSummaryStats,
    _compute_jobs_stats,
)
from hexaqueue_dashboard.adapters.ui.inspection_drawer.timeline import (
    render_drawer_dag_links,
    render_drawer_explain_and_logs,
    render_drawer_run_timeline,
    render_drawer_state_timeline,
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
    "ui",
]
