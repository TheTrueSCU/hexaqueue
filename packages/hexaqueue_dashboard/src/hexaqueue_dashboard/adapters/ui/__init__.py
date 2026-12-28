"""Modular NiceGUI view components for the Hexaqueue Operator Console.

Notes/Architectural Intent:
    Decomposes dashboard UI concerns (status badges, login, jobs table, runs DAG
    tree, inspection drawer) into focused, independently testable view modules.
"""

from hexaqueue_dashboard.adapters.ui.audit_view import (
    AUDIT_TABLE_COLUMNS,
    build_audit_rows,
    filter_audit_records,
    format_residency_provenance_rows,
    render_audit_trail_section,
)
from hexaqueue_dashboard.adapters.ui.collateral_view import (
    build_collateral_rows,
    compute_auto_removal_display,
    find_worker_cache_nodes,
    render_collateral_section,
)
from hexaqueue_dashboard.adapters.ui.fairshare_view import (
    build_fairshare_tree_nodes,
    render_fairshare_section,
)
from hexaqueue_dashboard.adapters.ui.history_view import (
    build_history_run_rows,
    filter_history_runs,
    paginate_history_items,
    render_history_section,
)
from hexaqueue_dashboard.adapters.ui.inspection_drawer import (
    dispatch_lifecycle_action,
    open_cancel_group_dialog,
    open_cancel_job_dialog,
    open_cancel_run_dialog,
    open_group_inspection_drawer,
    open_job_inspection_drawer,
    open_run_inspection_drawer,
    refresh_active_drawer,
    render_drawer_dag_links,
    render_drawer_explain_and_logs,
    render_drawer_run_timeline,
    render_drawer_state_timeline,
    request_job_cancellation,
)
from hexaqueue_dashboard.adapters.ui.jobs_table import (
    build_job_rows,
    compute_filtered_kpi_counts,
    filter_jobs,
    render_jobs_section,
    sort_job_rows,
)
from hexaqueue_dashboard.adapters.ui.login import (
    open_change_password_dialog,
    open_profile_dialog,
    render_login_panel,
    resolve_session_identity,
)
from hexaqueue_dashboard.adapters.ui.logs_view import (
    build_log_pre_html,
    fetch_job_logs,
    format_log_lines,
    render_live_log_viewer,
    render_live_logs_page,
)
from hexaqueue_dashboard.adapters.ui.nodes_view import (
    build_node_metrics_histogram_svg,
    build_node_rows,
    generate_cluster_topology_svg,
    open_node_inspection_drawer,
    record_node_metrics_samples,
    render_burst_pool_status_bar,
    render_nodes_section,
)
from hexaqueue_dashboard.adapters.ui.runs_tree import (
    build_dag_job_subtree,
    build_run_tree_nodes,
    build_single_run_tree_node,
    render_runs_section,
)
from hexaqueue_dashboard.adapters.ui.state import (
    ActiveDrawerState,
    ConsoleUIState,
    DrawerUIState,
    FilterUIState,
    HistoryUIState,
    JobsTableUIState,
    RunsTreeUIState,
)
from hexaqueue_dashboard.adapters.ui.status import (
    STATUS_BADGE_COLORS,
    STATUS_SORT_RANK,
    TERMINAL_DISPLAY_STATES,
    matches_status_filter,
    render_live_status_widget,
    resolve_group_display_status,
    resolve_job_display_status,
    resolve_run_display_status,
    status_sort_rank,
)

__all__ = [
    "ActiveDrawerState",
    "AUDIT_TABLE_COLUMNS",
    "build_audit_rows",
    "build_collateral_rows",
    "build_dag_job_subtree",
    "build_fairshare_tree_nodes",
    "build_history_run_rows",
    "build_job_rows",
    "build_log_pre_html",
    "build_node_metrics_histogram_svg",
    "build_node_rows",
    "build_run_tree_nodes",
    "build_single_run_tree_node",
    "compute_auto_removal_display",
    "compute_filtered_kpi_counts",
    "ConsoleUIState",
    "dispatch_lifecycle_action",
    "DrawerUIState",
    "fetch_job_logs",
    "filter_audit_records",
    "filter_history_runs",
    "filter_jobs",
    "FilterUIState",
    "find_worker_cache_nodes",
    "format_log_lines",
    "format_residency_provenance_rows",
    "generate_cluster_topology_svg",
    "HistoryUIState",
    "JobsTableUIState",
    "matches_status_filter",
    "open_cancel_group_dialog",
    "open_cancel_job_dialog",
    "open_cancel_run_dialog",
    "open_change_password_dialog",
    "open_group_inspection_drawer",
    "open_job_inspection_drawer",
    "open_node_inspection_drawer",
    "open_profile_dialog",
    "open_run_inspection_drawer",
    "paginate_history_items",
    "record_node_metrics_samples",
    "refresh_active_drawer",
    "render_audit_trail_section",
    "render_burst_pool_status_bar",
    "render_collateral_section",
    "render_drawer_dag_links",
    "render_drawer_explain_and_logs",
    "render_drawer_run_timeline",
    "render_drawer_state_timeline",
    "render_fairshare_section",
    "render_history_section",
    "render_jobs_section",
    "render_live_log_viewer",
    "render_live_logs_page",
    "render_live_status_widget",
    "render_login_panel",
    "render_nodes_section",
    "render_runs_section",
    "request_job_cancellation",
    "resolve_group_display_status",
    "resolve_job_display_status",
    "resolve_run_display_status",
    "resolve_session_identity",
    "RunsTreeUIState",
    "sort_job_rows",
    "STATUS_BADGE_COLORS",
    "status_sort_rank",
    "STATUS_SORT_RANK",
    "TERMINAL_DISPLAY_STATES",
]
