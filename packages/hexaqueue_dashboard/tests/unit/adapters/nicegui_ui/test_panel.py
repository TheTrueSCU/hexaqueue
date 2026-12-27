"""Unit tests for NiceGUI dashboard UI composition shell."""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from hexastack_auth.domain.models import Identity
from nicegui import app as nicegui_app

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_dashboard.adapters import nicegui_ui
from hexaqueue_dashboard.adapters.auth import DashboardAuthManager
from hexaqueue_dashboard.adapters.nicegui_ui import panel as _panel_mod
from hexaqueue_dashboard.adapters.nicegui_ui import sections as _sections_mod
from hexaqueue_dashboard.adapters.nicegui_ui import snapshot as _snapshot_mod
from hexaqueue_dashboard.adapters.ui import fairshare_view as fairshare_mod
from hexaqueue_dashboard.adapters.ui import jobs_table as jobs_mod
from hexaqueue_dashboard.adapters.ui import nodes_view as nodes_mod
from hexaqueue_dashboard.adapters.ui import runs_tree as runs_mod
from hexaqueue_dashboard.adapters.ui import status as status_mod
from hexaqueue_dashboard.adapters.ui.history_view import analytics as hist_analytics_mod
from hexaqueue_dashboard.adapters.ui.history_view import section as hist_section_mod
from hexaqueue_dashboard.adapters.ui.history_view import tables as hist_tables_mod
from hexaqueue_dashboard.adapters.ui.nodes_view import board as _nv_board
from hexaqueue_dashboard.adapters.ui.nodes_view import notifications as _nv_notif
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline


def test_mount_dashboard_ui_registers_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify mount_dashboard_ui wires FastAPI app and static JS cleanly."""
    app = FastAPI()
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    manager = DashboardAuthManager(jwt_secret="test-secret-for-nicegui-mount-32bytes")

    called: dict[str, Any] = {}
    monkeypatch.setattr(
        nicegui_ui.ui,
        "run_with",
        lambda target_app, **kwargs: called.update(
            {"app": target_app, "kwargs": kwargs}
        ),
    )
    monkeypatch.setattr(nicegui_app, "add_static_file", lambda **_k: "/static/live.js")

    nicegui_ui.mount_dashboard_ui(app, pipeline, auth_manager=manager)
    assert called["app"] is app
    assert called["kwargs"]["language"] == "en-US"
    static_dir = nicegui_ui._resolve_static_dir()
    assert static_dir is not None and static_dir.is_dir()


@pytest.mark.asyncio
async def test_console_panel_refresh_and_filters(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify _render_console_panel reactive refresh, filter sync, and logout."""
    fake_storage = SimpleNamespace(user={"jwt": "tok"})
    monkeypatch.setattr(nicegui_ui.nicegui_app, "storage", fake_storage)
    monkeypatch.setattr(_panel_mod.nicegui_app, "storage", fake_storage)

    def _fake_refreshable(fn: Any) -> Any:
        fn.refresh = lambda: None
        return fn

    captured_buttons: dict[str, Any] = {}
    captured_timers: list[Any] = []
    captured_on_changes: list[Any] = []
    js_calls: list[str] = []

    def _fake_button(label: str = "", *_a: object, **kwargs: Any) -> fake_el:
        if "on_click" in kwargs:
            captured_buttons[label] = kwargs["on_click"]
        return fake_el()

    def _fake_input(*_a: object, **kwargs: Any) -> fake_el:
        if "on_change" in kwargs:
            captured_on_changes.append(kwargs["on_change"])
        return fake_el()

    fake_ui = SimpleNamespace(
        element=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        label=lambda *_a, **_k: fake_el(),
        input=_fake_input,
        select=_fake_input,
        table=lambda *_a, **_k: fake_el(),
        tree=lambda *_a, **_k: fake_el(),
        dialog=lambda *_a, **_k: fake_el(),
        button=_fake_button,
        notify=lambda *_a, **_k: None,
        navigate=SimpleNamespace(reload=lambda: None),
        header=lambda *_a, **_k: fake_el(),
        html=lambda *_a, **_k: fake_el(),
        add_body_html=lambda *_a, **_k: None,
        refreshable=_fake_refreshable,
        timer=lambda _i, cb: captured_timers.append(cb),
        run_javascript=lambda code, *_a, **_k: js_calls.append(str(code)),
    )
    monkeypatch.setattr(nicegui_ui, "ui", fake_ui)
    monkeypatch.setattr(_panel_mod, "ui", fake_ui)
    monkeypatch.setattr(_sections_mod, "ui", fake_ui)
    monkeypatch.setattr(_snapshot_mod, "ui", fake_ui)
    monkeypatch.setattr(status_mod, "ui", fake_ui)
    monkeypatch.setattr(runs_mod, "ui", fake_ui)
    monkeypatch.setattr(jobs_mod, "ui", fake_ui)
    monkeypatch.setattr(nodes_mod, "ui", fake_ui)
    monkeypatch.setattr(_nv_board, "ui", fake_ui)
    monkeypatch.setattr(_nv_notif, "ui", fake_ui)
    monkeypatch.setattr(hist_analytics_mod, "ui", fake_ui)
    monkeypatch.setattr(hist_tables_mod, "ui", fake_ui)
    monkeypatch.setattr(hist_section_mod, "ui", fake_ui)
    monkeypatch.setattr(fairshare_mod, "ui", fake_ui)

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin", "user"}))

    await nicegui_ui._render_console_panel(pipeline, ident)

    for on_change_cb in captured_on_changes:
        res = on_change_cb(SimpleNamespace(value="user"))
        if inspect.isawaitable(res):
            awaited = await res
            assert awaited is None
        else:
            assert res is None
    captured_buttons["Clear Filters"]()

    js_calls.clear()
    await captured_buttons["Refresh"]()
    await captured_timers[0]()
    assert len(js_calls) >= 2
    assert "changed: true" in js_calls[0]
    assert "changed: false" in js_calls[1]

    captured_buttons["Active Nodes & Topology"]()
    captured_buttons["History Explorer"]()
    captured_buttons["Runs & DAG"]()
    captured_buttons["Jobs"]()

    captured_buttons["Sign Out"]()
    assert fake_storage.user.get("jwt") is None

    prev_fp = '{"kpi": {"node_count": 1}, "nodes": [["w-1", 10.0]], "jobs_runs": {"jobs": []}}'
    next_node_fp = '{"kpi": {"node_count": 1}, "nodes": [["w-1", 25.0]], "jobs_runs": {"jobs": []}}'
    any_j, kpi_j, body_j = nicegui_ui._selective_refresh_needed(
        "jobs", prev_fp, next_node_fp, force=False
    )
    assert any_j is True
    assert kpi_j is False
    assert body_j is False
    any_n, _kpi_n, body_n = nicegui_ui._selective_refresh_needed(
        "nodes", prev_fp, next_node_fp, force=False
    )
    assert any_n is True
    assert body_n is True
    _any_h, _kpi_h, body_h = nicegui_ui._selective_refresh_needed(
        "history", prev_fp, next_node_fp, force=False
    )
    assert body_h is False


@pytest.mark.parametrize(
    ("active_role", "expected_tabs", "forbidden_tabs"),
    [
        (
            "viewer",
            ["Jobs", "Runs & DAG", "History Explorer", "Teams"],
            [
                "Collateral & Quarantine",
                "Active Nodes & Topology",
                "Fair-Share & Quotas",
            ],
        ),
        (
            "user",
            [
                "Jobs",
                "Runs & DAG",
                "History Explorer",
                "Collateral & Quarantine",
                "Teams",
            ],
            ["Active Nodes & Topology", "Fair-Share & Quotas"],
        ),
        (
            "finops",
            [
                "Jobs",
                "Runs & DAG",
                "History Explorer",
                "Fair-Share & Quotas",
                "Teams",
            ],
            ["Collateral & Quarantine", "Active Nodes & Topology"],
        ),
        (
            "operator",
            [
                "Jobs",
                "Runs & DAG",
                "History Explorer",
                "Collateral & Quarantine",
                "Active Nodes & Topology",
                "Fair-Share & Quotas",
                "Teams",
            ],
            [],
        ),
        (
            "auditor",
            [
                "Jobs",
                "Runs & DAG",
                "History Explorer",
                "Collateral & Quarantine",
                "Active Nodes & Topology",
                "Fair-Share & Quotas",
                "Teams",
            ],
            [],
        ),
        (
            "admin",
            [
                "Jobs",
                "Runs & DAG",
                "History Explorer",
                "Collateral & Quarantine",
                "Active Nodes & Topology",
                "Fair-Share & Quotas",
                "Teams",
            ],
            [],
        ),
    ],
)
def test_role_view_gating_and_permission_tabs(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
    active_role: str,
    expected_tabs: list[str],
    forbidden_tabs: list[str],
) -> None:
    """Verify Viewing-as role bounding and permission-gated flat tab bar across roles."""
    from hexaqueue_core.domain.cqrs import ClusterStatsReport
    from hexaqueue_dashboard.adapters.ui.state import ConsoleUIState

    admin_ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))
    user_ident = Identity(user_id="bob", roles=frozenset({"user"}))

    assert nicegui_ui._resolve_is_admin_view(admin_ident, "admin") is True
    assert nicegui_ui._resolve_is_admin_view(admin_ident, "user") is False
    assert nicegui_ui._resolve_is_admin_view(user_ident, "admin") is False

    seen_buttons: list[str] = []
    seen_elements: list[str] = []
    fake_ui = SimpleNamespace(
        element=lambda tag, *_a, **_k: seen_elements.append(tag) or fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        label=lambda *_a, **_k: fake_el(),
        button=lambda label="", *_a, **_k: seen_buttons.append(label) or fake_el(),
    )
    monkeypatch.setattr(nicegui_ui, "ui", fake_ui)
    monkeypatch.setattr(_panel_mod, "ui", fake_ui)
    monkeypatch.setattr(_sections_mod, "ui", fake_ui)
    monkeypatch.setattr(_snapshot_mod, "ui", fake_ui)

    stats = ClusterStatsReport(
        total_jobs=0,
        pending_jobs=0,
        running_jobs=0,
        completed_jobs=0,
        failed_jobs=0,
        active_workers=0,
    )
    snapshot = (stats, [], [], [], "{}")
    ui_state = ConsoleUIState(active_role=active_role)

    nicegui_ui._render_kpi_and_tabs(
        snapshot, ui_state, lambda *_a, **_k: None, identity=admin_ident
    )
    assert "fieldset" in seen_elements
    assert seen_elements.count("fieldset") == seen_elements.count("legend")
    for tab in expected_tabs:
        assert tab in seen_buttons
    for tab in forbidden_tabs:
        assert tab not in seen_buttons


def test_apply_body_refresh_updates_nodes_table_in_place() -> None:
    """Verify nodes tab heartbeats update table rows in place without full refresh."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
    from hexaqueue_dashboard.adapters import nicegui_ui
    from hexaqueue_dashboard.adapters.ui.state import ConsoleUIState

    pulse = NodeTelemetryPulse(
        worker_id="node-local-01",
        cpu_utilization_pct=12.5,
        memory_used_mb=1024.0,
        memory_total_mb=4096.0,
        scratch_used_mb=100.0,
        scratch_total_mb=1000.0,
        load_average=(0.5, 0.4, 0.3),
        timestamp=datetime.now(UTC),
    )
    updated_calls = 0

    class FakeTable:
        def __init__(self) -> None:
            self.rows: list[dict[str, object]] = []

        def update(self) -> None:
            nonlocal updated_calls
            updated_calls += 1

    class FakeBody:
        def __init__(self) -> None:
            self.refreshed = 0

        def refresh(self) -> None:
            self.refreshed += 1

    table = FakeTable()
    body = FakeBody()
    ui_state = ConsoleUIState(tab="nodes")
    ui_state.node_table_ref["table"] = table
    ui_state.node_table_ref["workers"] = ("node-local-01",)

    next_data = (SimpleNamespace(), [pulse], [], [], "{}")
    nicegui_ui._apply_body_refresh(ui_state, next_data, body, force=False)
    assert updated_calls == 1
    assert body.refreshed == 0
    assert table.rows[0]["worker_id"] == "node-local-01"

    nicegui_ui._apply_body_refresh(ui_state, next_data, body, force=True)
    assert body.refreshed == 1

    # Different worker set falls back to full refresh
    ui_state.node_table_ref["workers"] = ("node-other",)
    nicegui_ui._apply_body_refresh(ui_state, next_data, body, force=False)
    assert body.refreshed == 2


def test_pwa_offline_fallback_mounted_on_dashboard_app() -> None:
    """Verify Hexaqueue PWA mounts branded /dashboard/offline.html and sw.js."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from hexastack_ui.adapters.nicegui.pwa import mount_pwa_assets

    app = FastAPI()
    mount_pwa_assets(
        app,
        name="Hexaqueue Operator Console",
        short_name="Hexaqueue",
        start_url="/dashboard/ui",
        scope="/dashboard/",
        theme_color="#0f172a",
        background_color="#1d4ed8",
        manifest_path="/dashboard/manifest.webmanifest",
        sw_path="/dashboard/sw.js",
        offline_path="/dashboard/offline.html",
        offline_title="Hexaqueue Console Unreachable",
        offline_message=(
            "Unable to reach the Hexaqueue controller. "
            "Check your network or Tailscale connection and try again."
        ),
        offline_retry_label="Retry Connection",
        offline_theme_color="#0f172a",
        offline_background_color="#020617",
        offline_accent_color="#1d4ed8",
        offline_auto_retry_seconds=15,
    )
    with TestClient(app) as client:
        offline_resp = client.get("/dashboard/offline.html")
        assert offline_resp.status_code == 200
        body = offline_resp.text
        assert "Hexaqueue Console Unreachable" in body
        assert "Retry Connection" in body
        assert "Tailscale" in body

        sw_resp = client.get("/dashboard/sw.js")
        assert sw_resp.status_code == 200
        assert "/dashboard/offline.html" in sw_resp.text
