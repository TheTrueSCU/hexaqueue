"""Unit tests for Dashboard Teams view row builder and NiceGUI rendering (#383)."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest

from hexaqueue_core.domain.rbac import AuthzContext, TeamMembership, TeamSpec
from hexaqueue_dashboard.adapters.ui.teams_view import (
    _open_create_team_dialog,
    _open_delete_team_dialog,
    _open_team_members_dialog,
    build_team_summary_rows,
    render_teams_section,
)


class _FakeEl:
    """Minimal NiceGUI widget stub supporting context manager, props, and classes."""

    def __init__(self, kind: str, *args: Any, **kwargs: Any) -> None:
        self.kind = kind
        self.args = args
        self.kwargs = kwargs
        self.value = kwargs.get("value", "")
        self.on_click: Any = kwargs.get("on_click")
        self.opened = False
        self.closed = False

    def __enter__(self) -> _FakeEl:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def classes(self, *_args: Any, **_kwargs: Any) -> _FakeEl:
        return self

    def props(self, *_args: Any, **_kwargs: Any) -> _FakeEl:
        return self

    def clear(self) -> None:
        return None

    def open(self) -> None:
        self.opened = True

    def close(self) -> None:
        self.closed = True


class _FakeUI:
    """Collects created widgets and notifications for hermetic UI assertions."""

    def __init__(self) -> None:
        self.buttons: list[_FakeEl] = []
        self.inputs: list[_FakeEl] = []
        self.selects: list[_FakeEl] = []
        self.labels: list[str] = []
        self.dialogs: list[_FakeEl] = []
        self.notifications: list[tuple[str, str]] = []

    def column(self, *a: Any, **k: Any) -> _FakeEl:
        return _FakeEl("column", *a, **k)

    def row(self, *a: Any, **k: Any) -> _FakeEl:
        return _FakeEl("row", *a, **k)

    def card(self, *a: Any, **k: Any) -> _FakeEl:
        return _FakeEl("card", *a, **k)

    def dialog(self, *a: Any, **k: Any) -> _FakeEl:
        el = _FakeEl("dialog", *a, **k)
        self.dialogs.append(el)
        return el

    def label(self, text: str = "", *_a: Any, **_k: Any) -> _FakeEl:
        self.labels.append(str(text))
        return _FakeEl("label", text)

    def badge(self, text: str = "", *_a: Any, **_k: Any) -> _FakeEl:
        return _FakeEl("badge", text)

    def icon(self, *_a: Any, **_k: Any) -> _FakeEl:
        return _FakeEl("icon")

    def separator(self, *_a: Any, **_k: Any) -> _FakeEl:
        return _FakeEl("separator")

    def input(self, label: str = "", *a: Any, **k: Any) -> _FakeEl:
        el = _FakeEl("input", label, *a, **k)
        self.inputs.append(el)
        return el

    def select(self, *a: Any, **k: Any) -> _FakeEl:
        el = _FakeEl("select", *a, **k)
        self.selects.append(el)
        return el

    def button(self, text: str = "", *a: Any, **k: Any) -> _FakeEl:
        el = _FakeEl("button", text, *a, **k)
        self.buttons.append(el)
        return el

    def notify(self, msg: str, type: str = "info") -> None:
        self.notifications.append((msg, type))


class _FakeTeamStore:
    """In-memory stub matching RbacPolicyPort team CRUD methods."""

    def __init__(self) -> None:
        self.teams: dict[str, TeamSpec] = {}
        self.members: dict[str, dict[str, TeamMembership]] = {}
        self.fail_next: str | None = None

    def create_team(self, spec: TeamSpec) -> TeamSpec:
        if self.fail_next == "create":
            self.fail_next = None
            raise RuntimeError("dup team")
        self.teams[spec.team_id] = spec
        self.members.setdefault(spec.team_id, {})
        return spec

    def list_teams(self) -> list[TeamSpec]:
        return list(self.teams.values())

    def delete_team(self, team_id: str) -> bool:
        if self.fail_next == "delete":
            self.fail_next = None
            raise RuntimeError("cannot delete")
        self.members.pop(team_id, None)
        return self.teams.pop(team_id, None) is not None

    def list_team_members(self, team_id: str) -> list[TeamMembership]:
        return list(self.members.get(team_id, {}).values())

    def upsert_team_membership(self, m: TeamMembership) -> None:
        if self.fail_next == "upsert":
            self.fail_next = None
            raise RuntimeError("missing principal")
        self.members.setdefault(m.team_id, {})[m.principal_id] = m

    def remove_team_membership(self, team_id: str, principal_id: str) -> bool:
        if self.fail_next == "remove":
            self.fail_next = None
            raise RuntimeError("remove failed")
        return self.members.get(team_id, {}).pop(principal_id, None) is not None


def _install_fake_ui(monkeypatch: pytest.MonkeyPatch) -> _FakeUI:
    fake_ui = _FakeUI()
    monkeypatch.setitem(sys.modules, "nicegui", SimpleNamespace(ui=fake_ui))
    return fake_ui


def test_build_team_summary_rows_rbac_scoping() -> None:
    """Verify visibility and per-team lead action flags for lead, member, and admin."""
    teams = [
        TeamSpec(team_id="platform", name="Platform", description="Core"),
        TeamSpec(team_id="ml", name="ML", description="Models"),
        TeamSpec(team_id="billing", name="Billing", description="FinOps"),
    ]
    members_by_team = {
        "platform": [
            TeamMembership(team_id="platform", principal_id="alice", role="lead"),
            TeamMembership(team_id="platform", principal_id="bob", role="member"),
        ],
        "ml": [
            TeamMembership(team_id="ml", principal_id="alice", role="member"),
        ],
        "billing": [],
    }

    alice_ctx = AuthzContext.from_roles(
        "alice", {"user"}, project_ids={"ml"}, lead_team_ids={"platform"}
    )
    alice_rows = build_team_summary_rows(teams, members_by_team, alice_ctx)
    assert [r.team_id for r in alice_rows] == ["ml", "platform"]
    by_id = {r.team_id: r for r in alice_rows}
    assert by_id["platform"].user_role == "lead"
    assert by_id["platform"].can_manage_members is True
    assert by_id["platform"].can_delete_team is False
    assert by_id["ml"].user_role == "member"
    assert by_id["ml"].can_manage_members is False

    admin_ctx = AuthzContext.from_roles("admin", {"admin"})
    admin_rows = build_team_summary_rows(teams, members_by_team, admin_ctx)
    assert [r.team_id for r in admin_rows] == ["billing", "ml", "platform"]
    assert all(r.can_manage_members and r.can_delete_team for r in admin_rows)

    auditor_ctx = AuthzContext.from_roles("carol", {"auditor"})
    auditor_rows = build_team_summary_rows(teams, members_by_team, auditor_ctx)
    assert len(auditor_rows) == 3
    assert all(r.user_role == "viewer" for r in auditor_rows)


def test_render_teams_section_states(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify unconfigured store, empty state, and populated team cards render cleanly."""
    ui = _install_fake_ui(monkeypatch)
    admin_ctx = AuthzContext.from_roles("admin", {"admin"})
    mutations = 0

    def _on_mutated() -> None:
        nonlocal mutations
        mutations += 1

    # Unconfigured store
    render_teams_section(None, admin_ctx, on_mutated=_on_mutated)
    assert any("not configured" in lbl for lbl in ui.labels)

    # Empty state (admin)
    store = _FakeTeamStore()
    auth_mgr = SimpleNamespace(rbac_store=store)
    ui.labels.clear()
    ui.buttons.clear()
    render_teams_section(auth_mgr, admin_ctx, on_mutated=_on_mutated)
    assert "No teams visible" in ui.labels
    create_btn = next(b for b in ui.buttons if b.args[0] == "Create Team")
    create_btn.on_click()
    assert ui.dialogs[-1].opened is True

    # Populated state
    store.create_team(TeamSpec(team_id="ops", name="Ops", description="Infra"))
    store.upsert_team_membership(
        TeamMembership(team_id="ops", principal_id="alice", role="lead")
    )
    ui.labels.clear()
    ui.buttons.clear()
    render_teams_section(auth_mgr, admin_ctx, on_mutated=_on_mutated)
    assert "Ops" in ui.labels
    members_btn = next(b for b in ui.buttons if b.args and b.args[0] == "Members")
    members_btn.on_click()
    delete_btn = next(b for b in ui.buttons if b.kwargs.get("icon") == "delete")
    delete_btn.on_click()
    assert mutations == 0


def test_team_dialogs_crud_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify create, delete, and members add/remove dialogs including error paths."""
    ui = _install_fake_ui(monkeypatch)
    store = _FakeTeamStore()
    mutations = 0

    def _on_mutated() -> None:
        nonlocal mutations
        mutations += 1

    # Create dialog: empty slug validation, error, success
    _open_create_team_dialog(store, on_mutated=_on_mutated)
    submit_btn = next(b for b in ui.buttons if b.args and b.args[0] == "Create")
    submit_btn.on_click()
    assert ui.notifications[-1][1] == "negative"
    ui.inputs[0].value = "platform"
    ui.inputs[1].value = "Platform"
    store.fail_next = "create"
    submit_btn.on_click()
    assert ui.notifications[-1][1] == "negative"
    submit_btn.on_click()
    assert ui.notifications[-1][1] == "positive"
    assert mutations == 1

    # Members dialog: empty state, validation, add error, add ok, remove error, remove ok
    admin_ctx = AuthzContext.from_roles("admin", {"admin"})
    row = build_team_summary_rows(
        store.list_teams(),
        {"platform": []},
        admin_ctx,
    )[0]
    ui.buttons.clear()
    ui.inputs.clear()
    ui.selects.clear()
    _open_team_members_dialog(store, row, on_mutated=_on_mutated)
    assert "No members assigned yet." in ui.labels
    add_btn = next(b for b in ui.buttons if b.args and b.args[0] == "Add")
    add_btn.on_click()
    assert ui.notifications[-1][1] == "negative"
    ui.inputs[0].value = "alice"
    ui.selects[0].value = "lead"
    store.fail_next = "upsert"
    add_btn.on_click()
    assert ui.notifications[-1][1] == "negative"
    add_btn.on_click()
    assert mutations == 2

    remove_btn = next(b for b in ui.buttons if b.kwargs.get("icon") == "person_remove")
    store.fail_next = "remove"
    remove_btn.on_click()
    assert ui.notifications[-1][1] == "negative"
    remove_btn.on_click()
    assert mutations == 3

    # Delete dialog: error + success
    ui.buttons.clear()
    _open_delete_team_dialog(store, row, on_mutated=_on_mutated)
    confirm_btn = next(b for b in ui.buttons if b.args and b.args[0] == "Delete")
    store.fail_next = "delete"
    confirm_btn.on_click()
    assert ui.notifications[-1][1] == "negative"
    confirm_btn.on_click()
    assert ui.notifications[-1][1] == "positive"
    assert mutations == 4
