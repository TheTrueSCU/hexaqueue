"""Dashboard Teams view helpers and NiceGUI rendering (#383).

Notes/Architectural Intent:
    Separates pure RBAC row-building logic (``build_team_summary_rows``) from
    NiceGUI widgets so team visibility, derived ``Role.TEAM_LEAD`` controls,
    and per-team lead scoping are thoroughly unit-tested without a browser.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from hexaqueue_core.domain.rbac import AuthzContext, TeamMembership, TeamSpec


@dataclass(frozen=True)
class TeamSummaryRow:
    """View-model row for the Dashboard Teams management table."""

    team_id: str
    name: str
    description: str
    member_count: int
    lead_ids: tuple[str, ...]
    user_role: str
    can_manage_members: bool
    can_delete_team: bool


def build_team_summary_rows(
    teams: Sequence[TeamSpec],
    members_by_team: Mapping[str, Sequence[TeamMembership]],
    authz_ctx: AuthzContext,
) -> list[TeamSummaryRow]:
    """Build RBAC-filtered team summary rows for ``authz_ctx``.

    Args:
        teams: All team specifications from the RBAC store.
        members_by_team: Mapping of ``team_id`` to its memberships.
        authz_ctx: Compiled ``AuthzContext`` for the active Dashboard user.

    Returns:
        Ordered list of ``TeamSummaryRow`` visible to the active user.
    """
    is_privileged = authz_ctx.is_elevated or "auditor" in authz_ctx.roles
    rows: list[TeamSummaryRow] = []
    for team in sorted(teams, key=lambda t: t.team_id):
        if not is_privileged and not authz_ctx.has_team_access(team.team_id):
            continue
        members = list(members_by_team.get(team.team_id, ()))
        lead_ids = tuple(sorted(m.principal_id for m in members if m.role == "lead"))
        if team.team_id in authz_ctx.lead_team_ids:
            user_role = "lead"
        elif team.team_id in authz_ctx.project_ids:
            user_role = "member"
        elif authz_ctx.is_elevated:
            user_role = "admin"
        else:
            user_role = "viewer"
        rows.append(
            TeamSummaryRow(
                team_id=team.team_id,
                name=team.name,
                description=team.description,
                member_count=len(members),
                lead_ids=lead_ids,
                user_role=user_role,
                can_manage_members=authz_ctx.is_team_lead(team.team_id),
                can_delete_team=authz_ctx.is_elevated,
            )
        )
    return rows


def _supports_team_store(store: Any) -> bool:
    """Return True when ``store`` implements team CRUD methods."""
    required = (
        "create_team",
        "list_teams",
        "delete_team",
        "upsert_team_membership",
        "remove_team_membership",
        "list_team_members",
    )
    return store is not None and all(hasattr(store, attr) for attr in required)


def _open_create_team_dialog(store: Any, *, on_mutated: Callable[[], Any]) -> None:
    """Open modal dialog for admins to create a new team."""
    from nicegui import ui

    with ui.dialog() as dialog, ui.card().classes("w-full max-w-md q-pa-md"):
        ui.label("Create Team").classes("text-h6 q-mb-sm")
        tid_input = ui.input("Team ID (slug)", placeholder="e.g. platform").classes(
            "w-full"
        )
        name_input = ui.input("Display Name", placeholder="e.g. Platform Team").classes(
            "w-full"
        )
        desc_input = ui.input(
            "Description (optional)", placeholder="Shared pools and budgets"
        ).classes("w-full")

        def _submit() -> None:
            team_id = str(tid_input.value or "").strip()
            name = str(name_input.value or "").strip() or team_id
            description = str(desc_input.value or "").strip()
            if not team_id:
                ui.notify("Team ID is required.", type="negative")
                return
            try:
                store.create_team(
                    TeamSpec(team_id=team_id, name=name, description=description)
                )
            except Exception as exc:
                ui.notify(f"Failed to create team: {exc}", type="negative")
                return
            dialog.close()
            ui.notify(f"Created team '{team_id}'.", type="positive")
            on_mutated()

        with ui.row().classes("w-full justify-end q-gutter-sm q-mt-md"):
            ui.button("Cancel", on_click=dialog.close).props("flat")
            ui.button("Create", on_click=_submit).props("color=primary")
    dialog.open()


def _open_delete_team_dialog(
    store: Any,
    row: TeamSummaryRow,
    *,
    on_mutated: Callable[[], Any],
) -> None:
    """Open confirmation modal for admins to delete a team."""
    from nicegui import ui

    with ui.dialog() as dialog, ui.card().classes("w-full max-w-sm q-pa-md"):
        ui.label(f"Delete team '{row.team_id}'?").classes("text-h6")
        ui.label(
            f"Removes '{row.name}' and its {row.member_count} membership(s). "
            "This cannot be undone."
        ).classes("text-body2 text-grey-4 q-mt-xs")

        def _confirm() -> None:
            try:
                store.delete_team(row.team_id)
            except Exception as exc:
                ui.notify(f"Failed to delete team: {exc}", type="negative")
                return
            dialog.close()
            ui.notify(f"Deleted team '{row.team_id}'.", type="positive")
            on_mutated()

        with ui.row().classes("w-full justify-end q-gutter-sm q-mt-md"):
            ui.button("Cancel", on_click=dialog.close).props("flat")
            ui.button("Delete", on_click=_confirm).props("color=negative")
    dialog.open()


def _render_member_list_item(
    store: Any,
    row: TeamSummaryRow,
    member: TeamMembership,
    *,
    on_changed: Callable[[], Any],
) -> None:
    """Render one team member row with optional lead/admin removal control."""
    from nicegui import ui

    pid = member.principal_id
    badge_color = "primary" if member.role == "lead" else "grey-7"
    with ui.row().classes(
        "w-full items-center justify-between q-pa-xs rounded bg-grey-9"
    ):
        with ui.row().classes("items-center q-gutter-xs"):
            ui.label(pid).classes("text-body2 font-mono")
            ui.badge(member.role).props(f"color={badge_color}")
        if row.can_manage_members:

            def _remove(target: str = pid) -> None:
                try:
                    store.remove_team_membership(row.team_id, target)
                except Exception as exc:
                    ui.notify(f"Failed to remove '{target}': {exc}", type="negative")
                    return
                on_changed()

            ui.button(icon="person_remove", on_click=_remove).props(
                "flat dense round color=negative "
                f'aria-label="Remove {pid} from {row.team_id}"'
            )


def _open_team_members_dialog(
    store: Any,
    row: TeamSummaryRow,
    *,
    on_mutated: Callable[[], Any],
) -> None:
    """Open modal displaying team members and lead/admin membership controls."""
    from nicegui import ui

    with ui.dialog() as dialog, ui.card().classes("w-full max-w-lg q-pa-md"):
        ui.label(f"Members — {row.name} ({row.team_id})").classes("text-h6 q-mb-sm")
        list_container = ui.column().classes("w-full q-gutter-xs")

        def _render_members() -> None:
            list_container.clear()
            members = list(store.list_team_members(row.team_id))
            with list_container:
                if not members:
                    ui.label("No members assigned yet.").classes(
                        "text-caption text-grey-5"
                    )
                    return
                for member in members:
                    _render_member_list_item(
                        store,
                        row,
                        member,
                        on_changed=lambda: (_render_members(), on_mutated()),
                    )

        _render_members()
        if row.can_manage_members:
            ui.separator().classes("q-my-sm")
            with ui.row().classes("w-full items-end q-gutter-sm no-wrap"):
                principal_input = ui.input(
                    "Principal ID", placeholder="username"
                ).classes("col")
                role_select = ui.select(
                    options=["member", "lead"],
                    value="member",
                    label="Role",
                ).classes("w-28")

                def _add_member() -> None:
                    pid = str(principal_input.value or "").strip()
                    if not pid:
                        ui.notify("Principal ID is required.", type="negative")
                        return
                    role_val: Literal["lead", "member"] = (
                        "lead"
                        if str(role_select.value or "member") == "lead"
                        else "member"
                    )
                    try:
                        store.upsert_team_membership(
                            TeamMembership(
                                team_id=row.team_id,
                                principal_id=pid,
                                role=role_val,
                            )
                        )
                    except Exception as exc:
                        ui.notify(f"Failed to add '{pid}': {exc}", type="negative")
                        return
                    principal_input.value = ""
                    _render_members()
                    on_mutated()

                ui.button("Add", icon="person_add", on_click=_add_member).props(
                    "color=primary"
                )

        with ui.row().classes("w-full justify-end q-mt-md"):
            ui.button("Close", on_click=dialog.close).props("flat")
    dialog.open()


def _render_team_card(
    store: Any,
    row: TeamSummaryRow,
    *,
    on_mutated: Callable[[], Any],
) -> None:
    """Render a single accessible team summary card with scoped action buttons."""
    from nicegui import ui

    role_color = {
        "lead": "primary",
        "admin": "deep-purple",
        "member": "positive",
    }.get(row.user_role, "grey-7")
    with (
        ui.card().classes("w-full q-pa-md"),
        ui.row().classes("w-full items-start justify-between no-wrap"),
    ):
        with ui.column().classes("q-gutter-xs"):
            with ui.row().classes("items-center q-gutter-xs"):
                ui.label(row.name).classes("text-subtitle1 text-weight-bold")
                ui.badge(row.team_id).props("outline color=grey-5")
                ui.badge(row.user_role).props(f"color={role_color}")
            if row.description:
                ui.label(row.description).classes("text-body2 text-grey-4")
            leads_text = ", ".join(row.lead_ids) if row.lead_ids else "None"
            ui.label(f"{row.member_count} member(s) · Leads: {leads_text}").classes(
                "text-caption text-grey-5"
            )
        with ui.row().classes("q-gutter-xs no-wrap"):
            ui.button(
                "Members",
                icon="group",
                on_click=lambda r=row: _open_team_members_dialog(
                    store, r, on_mutated=on_mutated
                ),
            ).props(f'flat dense aria-label="View members for {row.team_id}"')
            if row.can_delete_team:
                ui.button(
                    icon="delete",
                    on_click=lambda r=row: _open_delete_team_dialog(
                        store, r, on_mutated=on_mutated
                    ),
                ).props(
                    "flat dense round color=negative "
                    f'aria-label="Delete team {row.team_id}"'
                )


def render_teams_section(
    auth_manager: Any,
    authz_ctx: AuthzContext,
    *,
    on_mutated: Callable[[], Any],
) -> None:
    """Render the Dashboard Teams management tab (#383).

    Args:
        auth_manager: Optional ``DashboardAuthManager`` providing ``rbac_store``.
        authz_ctx: Compiled ``AuthzContext`` for the active Dashboard user.
        on_mutated: Callback invoked after creating/deleting teams or memberships.

    Notes/Architectural Intent:
        Delegates visibility filtering and button gating to
        ``build_team_summary_rows`` so admins, team leads, members, and
        auditors see strictly their authorized actions.
    """
    from nicegui import ui

    store = getattr(auth_manager, "rbac_store", None)
    with ui.column().classes("w-full q-gutter-md"):
        with ui.row().classes("w-full items-center justify-between"):
            with ui.column().classes("q-gutter-none"):
                ui.label("Teams & Memberships").classes("text-h6")
                ui.label(
                    "Manage M:N team memberships, TEAM-tier worker pools, and "
                    "derived team_lead scopes."
                ).classes("text-caption text-grey-5")
            if authz_ctx.is_elevated and _supports_team_store(store):
                ui.button(
                    "Create Team",
                    icon="group_add",
                    on_click=lambda: _open_create_team_dialog(
                        store, on_mutated=on_mutated
                    ),
                ).props("color=primary")

        if store is None or not _supports_team_store(store):
            ui.label(
                "Team management store is not configured on this Dashboard instance."
            ).classes("text-body2 text-warning")
            return

        teams = list(store.list_teams())
        members_by_team = {
            t.team_id: list(store.list_team_members(t.team_id)) for t in teams
        }
        rows = build_team_summary_rows(teams, members_by_team, authz_ctx)
        if not rows:
            hint = (
                "Create a team to scope TEAM-tier workers and fair-share budgets."
                if authz_ctx.is_elevated
                else "You are not currently assigned to any teams."
            )
            with ui.card().classes("w-full q-pa-lg items-center"):
                ui.icon("groups", size="md").classes("text-grey-5")
                ui.label("No teams visible").classes("text-subtitle1 q-mt-xs")
                ui.label(hint).classes("text-caption text-grey-5")
            return

        for row in rows:
            _render_team_card(store, row, on_mutated=on_mutated)


__all__ = [
    "build_team_summary_rows",
    "render_teams_section",
    "TeamSummaryRow",
]
