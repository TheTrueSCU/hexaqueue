"""Header, filter bar, tabs, and cluster body rendering for NiceGUI console."""

from __future__ import annotations

from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from nicegui import app as nicegui_app
from nicegui import ui

from hexaqueue_core.domain.cqrs import (
    ClusterStatsReport,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.rbac import (
    AuthzContext,
    compile_role_mask,
    roles_from_mask,
)
from hexaqueue_dashboard.adapters.auth import DashboardAuthManager
from hexaqueue_dashboard.adapters.feature_flags import HexaqueueFeatureFlags
from hexaqueue_dashboard.adapters.nicegui_ui.snapshot import (
    _render_kpi_cards,
    _resolve_is_admin_view,
)
from hexaqueue_dashboard.adapters.ui.audit_view import (
    load_dashboard_audit_records,
    render_audit_trail_section,
)
from hexaqueue_dashboard.adapters.ui.collateral_view import render_collateral_section
from hexaqueue_dashboard.adapters.ui.fairshare_view import render_fairshare_section
from hexaqueue_dashboard.adapters.ui.history_view import render_history_section
from hexaqueue_dashboard.adapters.ui.images_view import render_images_section
from hexaqueue_dashboard.adapters.ui.jobs_table import (
    compute_filtered_kpi_counts,
    render_jobs_section,
)
from hexaqueue_dashboard.adapters.ui.login import (
    open_profile_dialog,
)
from hexaqueue_dashboard.adapters.ui.nodes_view import (
    record_node_metrics_samples,
    render_nodes_section,
)
from hexaqueue_dashboard.adapters.ui.runs_tree import render_runs_section
from hexaqueue_dashboard.adapters.ui.state import ConsoleUIState
from hexaqueue_dashboard.adapters.ui.status import (
    JOB_STATUS_FILTER_OPTIONS,
    RUN_STATUS_FILTER_OPTIONS,
    render_live_status_widget,
)
from hexaqueue_dashboard.adapters.ui.teams_view import render_teams_section
from hexaqueue_server.domain.models import RunStatusReport
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse

_MULTI_TENANT_READ_PERMS: tuple[str, ...] = (
    "jobs.read.any",
    "jobs.read.project",
    "runs.read.project",
)


def _can_filter_owners(authz: AuthzContext) -> bool:
    """Return True when the active role can inspect multiple owners' jobs or runs."""
    return any(authz.has_permission(perm) for perm in _MULTI_TENANT_READ_PERMS)


def _collect_owner_options(
    jobs: list[JobSpec], runs: list[RunStatusReport]
) -> list[str]:
    """Return sorted distinct owner filter options prefixed with ``ALL``."""
    owners = {
        str(owner)
        for owner in (
            *(job.owner for job in jobs if job.owner),
            *(run.owner for run in runs if run.owner),
        )
    }
    return ["ALL", *sorted(owners)]


def _apply_role_switch(
    identity: Identity,
    ui_state: ConsoleUIState,
    new_role: str,
) -> None:
    """Update active view role and reset admin-only tabs/owner filters when stepping down."""
    ui_state.active_role = new_role
    authz = _resolve_authz_for_ui(identity, new_role)
    can_filter_owners = _can_filter_owners(authz)
    if not can_filter_owners:
        ui_state.filters.owner = "ALL"
        ui_state.history.owner = "ALL"
    if not _resolve_is_admin_view(identity, new_role) and ui_state.tab in (
        "nodes",
        "fairshare",
    ):
        ui_state.tab = "jobs"
    _sync_filter_controls(ui_state, can_filter_owners=can_filter_owners)


_TAB_SPECS: tuple[tuple[str, str, str, str, tuple[str, ...]], ...] = (
    (
        "jobs",
        "Jobs",
        "list_alt",
        "Switch to Jobs view",
        ("runs.read.any", "jobs.read.own", "jobs.read.project", "jobs.read.any"),
    ),
    (
        "runs",
        "Runs & DAG",
        "account_tree",
        "Switch to Runs and DAG view",
        ("runs.read.any", "runs.read.own", "runs.read.project"),
    ),
    (
        "history",
        "History Explorer",
        "history",
        "Switch to History Explorer view",
        ("runs.read.any", "jobs.read.own", "jobs.read.project", "jobs.read.any"),
    ),
    (
        "collateral",
        "Collateral & Quarantine",
        "verified_user",
        "Switch to Collateral and Quarantine view",
        ("collateral.read.own", "collateral.read.project", "collateral.read.any"),
    ),
    (
        "nodes",
        "Active Nodes & Topology",
        "hub",
        "Switch to Active Nodes and Topology view",
        ("cluster.topology.read",),
    ),
    (
        "fairshare",
        "Fair-Share & Quotas",
        "pie_chart",
        "Switch to Fair-Share and Quotas view",
        ("fairshare.read.own", "fairshare.read.any"),
    ),
    (
        "teams",
        "Teams",
        "groups",
        "Switch to Teams and Memberships view",
        ("runs.read.any", "jobs.read.own", "jobs.read.project", "jobs.read.any"),
    ),
    (
        "audit",
        "Audit Trail",
        "policy",
        "Switch to Audit Trail and Compliance view",
        ("audit.read",),
    ),
    (
        "images",
        "Golden Images",
        "layers",
        "Switch to Worker Golden Images view",
        ("cluster.topology.read",),
    ),
)


_TAB_GROUPS: tuple[
    tuple[str, tuple[tuple[str, str, str, str, tuple[str, ...]], ...]], ...
] = (
    (
        "Workloads",
        (
            _TAB_SPECS[0],
            _TAB_SPECS[1],
            _TAB_SPECS[2],
        ),
    ),
    (
        "Artifacts",
        (
            _TAB_SPECS[3],
            _TAB_SPECS[8],
        ),
    ),
    (
        "Cluster",
        (
            _TAB_SPECS[4],
            _TAB_SPECS[5],
        ),
    ),
    (
        "Organization & Governance",
        (
            _TAB_SPECS[6],
            _TAB_SPECS[7],
        ),
    ),
)


def resolve_visible_tab_groups(
    authz: AuthzContext,
) -> list[tuple[str, list[tuple[str, str, str, str, tuple[str, ...]]]]]:
    """Return purpose-grouped tabs visible to ``authz``, omitting empty groups."""
    groups: list[tuple[str, list[tuple[str, str, str, str, tuple[str, ...]]]]] = []
    for legend, specs in _TAB_GROUPS:
        visible = [
            spec for spec in specs if any(authz.has_permission(p) for p in spec[4])
        ]
        if visible:
            groups.append((legend, visible))
    return groups


def _resolve_authz_for_ui(
    identity: Identity | None,
    active_role: str,
    *,
    is_admin_view: bool = False,
) -> AuthzContext:
    """Resolve compiled AuthzContext for dashboard tab and KPI visibility."""
    if identity is not None:
        claims = getattr(identity, "claims", None) or {}
        raw_teams = claims.get("teams") if isinstance(claims, dict) else ()
        raw_lead_teams = claims.get("lead_teams") if isinstance(claims, dict) else ()
        return AuthzContext.from_roles(
            identity.user_id,
            identity.roles or {"user"},
            explicit_permissions=identity.permissions,
            project_ids=[str(t) for t in (raw_teams or ()) if str(t).strip()],
            lead_team_ids=[str(t) for t in (raw_lead_teams or ()) if str(t).strip()],
            active_role=active_role,
        )
    return AuthzContext.from_roles("default", ["admin"] if is_admin_view else ["user"])


def _render_kpi_and_tabs(
    snapshot: tuple[
        ClusterStatsReport,
        list[NodeTelemetryPulse],
        list[JobSpec],
        list[RunStatusReport],
        str,
    ],
    ui_state: ConsoleUIState,
    on_switch_view: Any,
    *,
    identity: Identity | None = None,
    is_admin_view: bool = True,
) -> None:
    """Render summary KPI cards and permission-gated view tabs above the filter bar.

    Args:
        snapshot: Current cluster snapshot tuple.
        ui_state: Unified ConsoleUIState holding active tab, active role, and filters.
        on_switch_view: Callback to switch active tab and optional status filter.
        identity: Optional authenticated Identity used for RBAC permission gating.
        is_admin_view: Fallback elevation flag when ``identity`` is omitted.

    Notes/Architectural Intent:
        Rendered in its own refreshable slot above the persistent filter row so
        tab-scoped filters appear visually below the tabs without losing focus.
        Tab visibility is driven directly by compiled ``AuthzContext`` permissions
        rather than binary User/Admin boxes.
    """
    authz = _resolve_authz_for_ui(
        identity, ui_state.active_role, is_admin_view=is_admin_view
    )
    stats, nodes, jobs, _runs, _fp = snapshot
    total_cnt, running_cnt, pending_cnt, is_filtered = compute_filtered_kpi_counts(
        jobs,
        search_text=ui_state.filters.search,
        status_filter=ui_state.filters.status,
        owner_filter=ui_state.filters.owner,
    )
    total_label = (
        f"Total Jobs: {total_cnt} / {stats.total_jobs}"
        if is_filtered
        else f"Total Jobs: {total_cnt}"
    )
    kpi_cards: list[tuple[str, str, Any]] = [
        (
            total_label,
            "Show all jobs",
            lambda: on_switch_view("jobs", status_filter="ALL"),
        ),
        (
            f"Running: {running_cnt}",
            "Filter to running jobs",
            lambda: on_switch_view("jobs", status_filter="RUNNING"),
        ),
        (
            f"Pending: {pending_cnt}",
            "Filter to pending jobs",
            lambda: on_switch_view("jobs", status_filter="PENDING"),
        ),
    ]
    if authz.has_permission("cluster.topology.read"):
        kpi_cards.append(
            (
                f"Active Nodes: {len(nodes)}",
                "View active nodes and cluster topology",
                lambda: on_switch_view("nodes"),
            )
        )
    _render_kpi_cards(kpi_cards)

    with ui.row().classes("w-full items-stretch flex-wrap gap-3 mt-4"):
        tab = ui_state.tab
        for legend, visible_specs in resolve_visible_tab_groups(authz):
            with ui.element("fieldset").classes(
                "flex flex-wrap items-center gap-2 border border-slate-700 "
                "rounded px-3 pt-1 pb-2"
            ):
                with ui.element("legend").classes(
                    "text-xs font-medium text-slate-300 px-1"
                ):
                    ui.label(legend)
                for tab_key, label, icon, aria_label, _required_perms in visible_specs:
                    color = "primary" if tab == tab_key else "grey-8"
                    ui.button(
                        label,
                        on_click=lambda _e=None, k=tab_key: on_switch_view(k),
                        icon=icon,
                        color=color,
                    ).props(f'size="sm" aria-label="{aria_label}"')

    if tab == "jobs":
        ui.label("Jobs").classes("text-lg font-semibold mt-4")
    elif tab == "runs":
        ui.label("Runs & DAG Tree").classes("text-lg font-semibold mt-4")


async def _render_cluster_body_content(
    pipeline: ExecutionPipeline,
    identity: Identity,
    snapshot: tuple[
        ClusterStatsReport,
        list[NodeTelemetryPulse],
        list[JobSpec],
        list[RunStatusReport],
        str,
    ],
    ui_state: ConsoleUIState,
    *,
    auth_manager: DashboardAuthManager | None = None,
    on_mutated: Any,
    on_filter_run: Any,
    on_refresh: Any,
) -> None:
    """Render the active tab body below the tab-scoped filter bar.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        snapshot: Current cluster snapshot tuple.
        ui_state: Unified ConsoleUIState holding tab, filters, and drawer state.
        auth_manager: Optional ``DashboardAuthManager`` providing ``rbac_store``.
        on_mutated: Async callback invoked after lifecycle mutations.
        on_filter_run: Callback to filter the jobs table to a run ID.
        on_refresh: Callback to refresh console views.

    Notes/Architectural Intent:
        Extracted from `_render_console_panel` to keep the refreshable body
        modular and well below the cognitive complexity threshold.
    """
    _stats, nodes, jobs, runs, _fp = snapshot
    record_node_metrics_samples(ui_state.node_metrics_history, nodes)
    is_admin_view = _resolve_is_admin_view(identity, ui_state.active_role)
    authz = _resolve_authz_for_ui(
        identity, ui_state.active_role, is_admin_view=is_admin_view
    )
    can_filter_owners = _can_filter_owners(authz)
    _sync_filter_controls(
        ui_state,
        can_filter_owners=can_filter_owners,
        owner_options=_collect_owner_options(jobs, runs),
    )
    if not is_admin_view and ui_state.tab in ("nodes", "fairshare"):
        ui_state.tab = "jobs"
    tab = ui_state.tab

    if tab == "nodes" and is_admin_view:
        render_nodes_section(
            nodes,
            jobs,
            pipeline=pipeline,
            identity=identity,
            drawer_state=ui_state.drawer,
            metrics_history=ui_state.node_metrics_history,
            node_table_ref=ui_state.node_table_ref,
            scaling=ui_state.latest_scaling,
            on_reconciled=on_mutated,
            show_csp_details=ui_state.show_csp_details,
        )
        return
    ui_state.node_table_ref.clear()

    if tab == "fairshare" and is_admin_view:
        await render_fairshare_section(
            pipeline, identity, nodes, _stats, scaling=ui_state.latest_scaling
        )
        return

    if tab == "teams":
        render_teams_section(
            auth_manager,
            authz,
            on_mutated=on_refresh,
        )
        return

    if tab == "audit" and (is_admin_view or "auditor" in authz.roles):
        render_audit_trail_section(
            ui,
            load_dashboard_audit_records(auth_manager),
        )
        return

    if tab == "images" and authz.has_permission("cluster.topology.read"):
        from hexaqueue_dashboard.adapters.ui.nodes_view.manifest import (
            image_catalog_to_records,
            load_default_image_catalog,
        )

        catalog = load_default_image_catalog()
        records = image_catalog_to_records(catalog)
        active_id = next(
            (r.image_id for r in records if r.state.value == "active"), None
        )
        prev_id = next(
            (r.image_id for r in records if r.state.value == "previous"), None
        )
        render_images_section(
            ui,
            records,
            active_image_id=active_id,
            previous_image_id=prev_id,
            is_admin=is_admin_view,
            show_csp_details=ui_state.show_csp_details,
        )
        return

    if tab == "collateral":
        await render_collateral_section(
            pipeline,
            identity,
            jobs,
            nodes,
            is_admin=is_admin_view,
            on_mutated=on_mutated,
            drawer_state=ui_state.drawer,
        )
        return

    if tab == "history":
        render_history_section(
            pipeline,
            identity,
            runs,
            jobs,
            ui_state.history,
            ui_state.drawer,
            on_mutated=on_mutated,
            on_filter_run=on_filter_run,
            is_admin_view=is_admin_view,
            can_filter_owners=can_filter_owners,
            on_refresh=on_refresh,
        )
        return

    if tab == "runs":
        render_runs_section(
            pipeline,
            identity,
            runs,
            jobs,
            on_mutated=on_mutated,
            on_filter_run=on_filter_run,
            on_refresh=on_refresh,
            show_heading=False,
            filters=ui_state.filters,
            tree_state=ui_state.runs_tree,
            drawer_state=ui_state.drawer,
        )
        return

    await render_jobs_section(
        pipeline,
        identity,
        jobs=jobs,
        runs=runs,
        on_mutated=on_mutated,
        on_filter_run=on_filter_run,
        on_refresh=on_refresh,
        show_heading=False,
        filters=ui_state.filters,
        table_state=ui_state.jobs_table,
        drawer_state=ui_state.drawer,
    )


def _sync_filter_controls(
    ui_state: ConsoleUIState,
    *,
    can_filter_owners: bool | None = None,
    owner_options: list[str] | None = None,
) -> None:
    """Sync filter bar visibility and valid status/owner options with the active tab.

    Args:
        ui_state: Unified ConsoleUIState holding tab and FilterUIState.
        can_filter_owners: Optional override controlling Owner Filter visibility.
        owner_options: Optional updated list of owner options (prefixed with ``ALL``).

    Notes/Architectural Intent:
        Extracted from `_render_console_panel` to keep cognitive complexity
        low while updating tab-specific status options without recreating
        input widgets.
    """
    tab = ui_state.tab
    filter_row = ui_state.filters.controls.get("filter_row")
    if filter_row is not None:
        filter_row.set_visibility(tab in ("jobs", "runs"))
    status_select = ui_state.filters.controls.get("status_select")
    if status_select is not None and tab in ("jobs", "runs"):
        valid_opts = (
            RUN_STATUS_FILTER_OPTIONS if tab == "runs" else JOB_STATUS_FILTER_OPTIONS
        )
        status_select.options = valid_opts
        if ui_state.filters.status not in valid_opts:
            ui_state.filters.status = "ALL"
            status_select.value = "ALL"
        if hasattr(status_select, "update"):
            status_select.update()
    owner_select = ui_state.filters.controls.get("owner_select")
    if owner_select is not None:
        if can_filter_owners is not None:
            owner_select.set_visibility(can_filter_owners)
            if not can_filter_owners:
                ui_state.filters.owner = "ALL"
                owner_select.value = "ALL"
        if owner_options is not None:
            owner_select.options = owner_options
            if ui_state.filters.owner not in owner_options:
                ui_state.filters.owner = "ALL"
                owner_select.value = "ALL"
        if hasattr(owner_select, "update"):
            owner_select.update()


def _render_console_header(
    identity: Identity,
    roles_label: str,
    live_status_js_url: str | None,
    auth_manager: DashboardAuthManager | None,
    on_refresh: Any,
    *,
    active_role: str = "user",
    on_role_change: Any = None,
    show_csp_details: bool = False,
    on_csp_toggle: Any = None,
    nodes_getter: Any = None,
    feature_flags: HexaqueueFeatureFlags | None = None,
) -> None:
    """Render top navigation header with live badge, role switcher, CSP toggle, refresh, and sign-out."""
    authz_ctx = AuthzContext.from_roles(
        identity.user_id,
        identity.roles,
        explicit_permissions=identity.permissions,
        active_role=active_role,
    )
    flags = feature_flags or HexaqueueFeatureFlags()
    full_mask = compile_role_mask(identity.roles, expand_implications=True)
    implied_roles = sorted(roles_from_mask(full_mask))
    with ui.header().classes(
        "items-center justify-between flex-wrap gap-2 px-4 sm:px-6"
    ):
        ui.label("Hexaqueue Operator Console").classes("text-lg font-bold")
        with ui.row().classes("items-center flex-wrap gap-2"):
            render_live_status_widget(live_status_js_url)
            if (
                len(implied_roles) > 1
                and on_role_change is not None
                and flags.is_enabled("ui.role_switcher", authz_ctx)
            ):
                ui.select(
                    options=implied_roles,
                    value=active_role
                    if active_role in implied_roles
                    else implied_roles[0],
                    label="Viewing as",
                    on_change=lambda ev: on_role_change(
                        str(getattr(ev, "value", active_role) or active_role)
                    ),
                ).props(
                    'dense outlined dark options-dense bg-color="grey-10" '
                    'label-color="white" color="white" '
                    'aria-label="Select active view role"'
                ).classes("w-36")
            if (
                hasattr(ui, "switch")
                and authz_ctx.can_inspect_native
                and on_csp_toggle is not None
                and flags.is_enabled("ui.csp_native_toggle", authz_ctx)
            ):
                ui.switch(
                    "Show CSP Details",
                    value=show_csp_details,
                    on_change=lambda ev: on_csp_toggle(
                        bool(getattr(ev, "value", False))
                    ),
                ).props(
                    'dark color="amber" aria-label="Toggle native CSP details"'
                ).tooltip(
                    "Reveal native cloud IDs, subnets, and unblended provider telemetry"
                )
            ui.label(f"{identity.user_id} ({roles_label})").classes("text-sm")
            ui.button(
                "Refresh",
                on_click=on_refresh,
                icon="refresh",
            ).props('aria-label="Refresh cluster status"').tooltip("Refresh status")
            if auth_manager is not None:
                ui.button(
                    "Profile",
                    on_click=lambda: open_profile_dialog(
                        auth_manager,
                        identity,
                        nodes=nodes_getter() if callable(nodes_getter) else (),
                    ),
                    icon="account_circle",
                ).props('aria-label="Open operator profile"').tooltip(
                    "GitHub link, password, workstations, and sign out"
                )
            else:

                def _logout() -> None:
                    nicegui_app.storage.user.pop("jwt", None)
                    ui.navigate.reload()

                ui.button("Sign Out", on_click=_logout, icon="logout").props(
                    'aria-label="Sign out"'
                ).tooltip("Sign out")


def _render_filter_bar(
    ui_state: ConsoleUIState,
    on_refresh_views: Any,
    on_clear_filters: Any,
) -> None:
    """Render persistent search, status filter, and clear-filters controls."""
    filter_row = ui.row().classes("w-full items-center flex-wrap gap-3 mt-4")
    ui_state.filters.controls["filter_row"] = filter_row
    with filter_row:

        def _on_search_change(ev: object) -> None:
            new_val = str(getattr(ev, "value", "") or "")
            if new_val != ui_state.filters.search:
                ui_state.filters.search = new_val
                on_refresh_views()

        def _on_status_change(ev: object) -> None:
            new_val = str(getattr(ev, "value", "ALL") or "ALL")
            if new_val != ui_state.filters.status:
                ui_state.filters.status = new_val
                on_refresh_views()

        def _on_owner_change(ev: object) -> None:
            new_val = str(getattr(ev, "value", "ALL") or "ALL")
            if new_val != ui_state.filters.owner:
                ui_state.filters.owner = new_val
                on_refresh_views()

        ui_state.filters.controls["search_input"] = (
            ui.input(
                label="Search Jobs / Runs / Workers",
                placeholder="Filter by job ID, run ID, name, or worker...",
                on_change=_on_search_change,
            )
            .props('clearable aria-label="Filter jobs by ID, run ID, name, or worker"')
            .classes("w-full sm:w-80")
        )
        ui_state.filters.controls["status_select"] = (
            ui.select(
                options=JOB_STATUS_FILTER_OPTIONS,
                value="ALL",
                label="Status Filter",
                on_change=_on_status_change,
            )
            .props('aria-label="Filter jobs by status"')
            .classes("w-full sm:w-48")
        )
        owner_select = (
            ui.select(
                options=["ALL"],
                value=ui_state.filters.owner,
                label="Owner Filter",
                on_change=_on_owner_change,
            )
            .props('aria-label="Filter jobs or runs by owner"')
            .classes("w-full sm:w-44")
        )
        owner_select.set_visibility(False)
        ui_state.filters.controls["owner_select"] = owner_select
        ui.button(
            "Clear Filters",
            on_click=on_clear_filters,
            icon="filter_alt_off",
        ).props(
            'size="sm" color="primary" aria-label="Clear search and status filters"'
        ).tooltip("Reset search and status filters")


__all__ = [
    "_apply_role_switch",
    "_can_filter_owners",
    "_collect_owner_options",
    "_render_cluster_body_content",
    "_render_console_header",
    "_render_filter_bar",
    "_render_kpi_and_tabs",
    "_resolve_authz_for_ui",
    "_sync_filter_controls",
    "_TAB_SPECS",
]
