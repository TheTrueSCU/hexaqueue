"""Unit tests for Active Nodes table and diagrams cluster topology SVG."""

from __future__ import annotations

import html
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hexastack_auth.domain.models import Identity

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState, JobStatus
from hexaqueue_dashboard.adapters.ui import nodes_view as nodes_mod
from hexaqueue_dashboard.adapters.ui.nodes_view import board as _board_mod
from hexaqueue_dashboard.adapters.ui.nodes_view import notifications as _notif_mod
from hexaqueue_dashboard.adapters.ui.nodes_view import topology as _topo_mod
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse


def test_build_node_rows_and_topology_svg(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
    tmp_path: Path,
) -> None:
    """Verify node table row formatting and diagrams SVG generation + fallback."""
    pulse = NodeTelemetryPulse(
        worker_id="oci-worker-1",
        active_jobs=1,
        cpu_utilization_pct=42.5,
        memory_used_mb=2048,
        memory_total_mb=8192,
        load_average=(1.25, 0.9, 0.7),
        scratch_used_mb=100,
        scratch_total_mb=1000,
    )
    running_job = JobSpec(
        id="j-1",
        run_id="r-1",
        name="task-1",
        command="echo ok",
        assigned_worker_id="oci-worker-1",
        status=JobStatus(state=JobState.RUNNING),
    )

    rows = nodes_mod.build_node_rows([pulse], [running_job])
    assert len(rows) == 1
    assert rows[0]["worker_id"] == "oci-worker-1"
    assert "j-1" in str(rows[0]["active_jobs"])
    assert rows[0]["cpu_pct"] == "42.5%"

    nodes_mod._TOPOLOGY_SVG_CACHE.clear()
    svg = nodes_mod.generate_cluster_topology_svg([pulse], [running_job])
    svg_text = html.unescape(svg)
    assert "<svg" in svg
    assert 'xlink:href="/' not in svg
    assert "oci-worker-1" in svg_text
    assert "CPU 42%" not in svg_text
    assert "Jobs 1" not in svg_text

    pulse_two = NodeTelemetryPulse(
        worker_id="baseline-controller-01",
        active_jobs=0,
        cpu_utilization_pct=10.0,
        memory_used_mb=1024,
        memory_total_mb=8192,
        load_average=(0.2, 0.2, 0.2),
        scratch_used_mb=50,
        scratch_total_mb=1000,
    )
    svg_two = nodes_mod.generate_cluster_topology_svg([pulse, pulse_two], [running_job])
    svg_two_text = html.unescape(svg_two)
    assert svg_two != svg
    assert "baseline-controller-01" in svg_two_text
    assert "oci-worker-1" in svg_two_text
    assert "Baseline" in svg_two_text

    icon_file = tmp_path / "vm.png"
    icon_file.write_bytes(b"\x89PNG\r\n\x1a\n")
    inlined_svg = nodes_mod._inline_svg_images(
        f'<svg><image xlink:href="{icon_file}"/></svg>'
    )
    assert "data:image/png;base64," in inlined_svg
    assert str(icon_file) not in inlined_svg

    # Exercise fallback SVG when Diagram raises
    nodes_mod._TOPOLOGY_SVG_CACHE.clear()
    monkeypatch.setattr(
        _topo_mod,
        "Diagram",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("no dot")),
    )
    fallback_svg = nodes_mod.generate_cluster_topology_svg([pulse], [running_job])
    assert "<svg" in fallback_svg
    assert "Workers (1)" in fallback_svg

    rendered: list[str] = []
    fake_ui = SimpleNamespace(
        label=lambda *_a, **_k: fake_el(),
        table=lambda *_a, **_k: fake_el(),
        html=lambda content, **_k: rendered.append(str(content)),
    )
    monkeypatch.setattr(nodes_mod, "ui", fake_ui)
    monkeypatch.setattr(_board_mod, "ui", fake_ui)
    monkeypatch.setattr(_notif_mod, "ui", fake_ui)
    nodes_mod.render_nodes_section([pulse], [running_job])
    nodes_mod.render_nodes_section([], [])
    assert len(rendered) == 2


@pytest.mark.asyncio
async def test_node_metrics_histogram_and_bastion_drawer(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify per-node metrics histogram, drawer, and Bastion Session Launcher."""
    history: dict[str, list[dict[str, float | str]]] = {}
    t0 = datetime.now(UTC)
    p1 = NodeTelemetryPulse(
        worker_id="w-1",
        cpu_utilization_pct=42.5,
        memory_used_mb=2048,
        memory_total_mb=8192,
        scratch_used_mb=1024,
        scratch_total_mb=10240,
        load_average=(1.0, 0.9, 0.8),
        active_jobs=1,
        timestamp=t0,
    )
    p2 = p1.model_copy(
        update={
            "cpu_utilization_pct": 70.0,
            "timestamp": t0 + timedelta(seconds=5),
        }
    )
    empty_svg = nodes_mod.build_node_metrics_histogram_svg([], label="CPU %")
    assert "Awaiting telemetry samples" in empty_svg

    nodes_mod.record_node_metrics_samples(history, [p1])
    nodes_mod.record_node_metrics_samples(history, [p1])  # deduped same ts
    nodes_mod.record_node_metrics_samples(history, [p2])
    assert len(history["w-1"]) == 2
    hist_svg = nodes_mod.build_node_metrics_histogram_svg(history["w-1"], label="CPU %")
    assert "latest 70.0%" in hist_svg

    buttons: dict[str, Any] = {}
    html_out: list[str] = []

    def _cap_btn(label: str = "", *_a: object, **kwargs: Any) -> Any:
        if "on_click" in kwargs:
            buttons[label] = kwargs["on_click"]
        return fake_el()

    fake_ui = SimpleNamespace(
        dialog=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        label=lambda *_a, **_k: fake_el(),
        button=_cap_btn,
        html=lambda content, **_k: html_out.append(str(content)) or fake_el(),
        timer=lambda *_a, **_k: fake_el(),
    )
    monkeypatch.setattr(nodes_mod, "ui", fake_ui)
    monkeypatch.setattr(_board_mod, "ui", fake_ui)
    monkeypatch.setattr(_notif_mod, "ui", fake_ui)

    controller = LocalSchedulerControllerAdapter(queue=InMemoryJobQueueAdapter())
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))

    await nodes_mod.open_node_inspection_drawer(
        p2,
        [],
        pipeline=pipeline,
        identity=ident,
        metrics_history=history,
    )
    await buttons["Launch Bastion Session"]()
    has_ssh_cmd = any("hq node ssh w-1" in chunk for chunk in html_out)
    assert has_ssh_cmd is True
    assert "Close Bastion Session" in buttons
    buttons["Close Bastion Session"]()
    assert "Launch Bastion Session" in buttons


def test_render_nodes_section_populates_and_clears_node_table_ref(
    monkeypatch: Any,
    fake_el: type[Any],
    fake_table: type[Any],
) -> None:
    """Verify render_nodes_section tracks live table handle and clears when empty."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
    from hexaqueue_dashboard.adapters.ui import nodes_view as nodes_mod
    from hexaqueue_dashboard.adapters.ui.nodes_view import board as _board_mod
    from hexaqueue_dashboard.adapters.ui.nodes_view import notifications as _notif_mod

    fake_ui = SimpleNamespace(
        label=lambda *_a, **_k: fake_el(),
        table=lambda *_a, **_k: fake_table(),
        html=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
    )
    monkeypatch.setattr(nodes_mod, "ui", fake_ui)
    monkeypatch.setattr(_board_mod, "ui", fake_ui)
    monkeypatch.setattr(_notif_mod, "ui", fake_ui)

    pulse = NodeTelemetryPulse(
        worker_id="w-ref-1",
        cpu_utilization_pct=20.0,
        memory_used_mb=512.0,
        memory_total_mb=2048.0,
        scratch_used_mb=10.0,
        scratch_total_mb=100.0,
        load_average=(0.2, 0.2, 0.2),
        timestamp=datetime.now(UTC),
    )
    ref: dict[str, Any] = {}
    history: dict[str, list[dict[str, float | str]]] = {}
    nodes_mod.render_nodes_section(
        [pulse], [], metrics_history=history, node_table_ref=ref
    )
    assert ref["workers"] == ("w-ref-1",)
    assert "w-ref-1" in ref["nodes_by_id"]

    nodes_mod.render_nodes_section([], [], metrics_history=history, node_table_ref=ref)
    assert ref == {}


def test_node_ttl_column_ghost_rows_and_topology_scaling(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify #214 TTL column and #218 burst-pool status bar, ghost rows, and SVG cache."""
    from hexaqueue_core.domain.config import CspProvider
    from hexaqueue_core.domain.pool import (
        AutoscalerDecision,
        ClusterScalingSnapshot,
        InstancePoolState,
    )

    col_names = [col["name"] for col in nodes_mod.NODE_TABLE_COLUMNS]
    assert col_names.index("ttl") == col_names.index("last_seen") + 1

    now = datetime.now(UTC)
    baseline = NodeTelemetryPulse(
        worker_id="baseline-controller-01",
        worker_kind="baseline",
        cpu_utilization_pct=15.0,
        memory_used_mb=1024,
        memory_total_mb=4096,
        load_average=(0.1, 0.1, 0.1),
        scratch_used_mb=100,
        scratch_total_mb=1000,
        heartbeat_ttl_seconds=55.0,
        timestamp=now,
    )
    burst_idle = NodeTelemetryPulse(
        worker_id="oci-worker-1",
        worker_kind="burst",
        active_jobs=0,
        idle_since=now - timedelta(minutes=1),
        scale_down_at=now + timedelta(minutes=4),
        idle_ttl_seconds=300,
        heartbeat_ttl_seconds=50.0,
        cpu_utilization_pct=2.0,
        memory_used_mb=512,
        memory_total_mb=8192,
        load_average=(0.05, 0.05, 0.05),
        scratch_used_mb=100,
        scratch_total_mb=1000,
        timestamp=now,
    )
    scaling = ClusterScalingSnapshot(
        pool_id="pool-a1",
        pool_ids=["pool-a1"],
        pool_state=InstancePoolState(
            pool_id="pool-a1",
            provider=CspProvider.OCI,
            min_nodes=0,
            max_nodes=4,
            desired_nodes=3,
            current_nodes=1,
            ready_nodes=1,
        ),
        csp_lifecycle_state="SCALING",
        scale_up_elapsed_seconds=45.0,
        scale_up_grace_seconds=180.0,
        scaling_status="SCALING_UP",
        last_decision=AutoscalerDecision(
            pool_id="pool-a1",
            action="SCALE_UP",
            current_nodes=1,
            target_nodes=3,
            pending_jobs=5,
            reason="Queue backlog",
        ),
        last_decision_at=now,
        pool_circuit={
            "state": "OPEN",
            "reason": "Out of capacity",
            "retry_after_seconds": 120.0,
            "trip_count": 2,
        },
        budget_strategy="FIXED_DAILY_CAP",
        recommended_max_nodes=3,
    )

    rows = nodes_mod.build_node_rows([baseline, burst_idle], scaling=scaling)
    assert len(rows) == 4  # 2 registered + 2 ghost provisioning rows
    assert rows[0]["ttl"] == "Baseline (∞)"
    assert rows[1]["ttl"] != "Baseline (∞)"
    assert rows[2]["is_ghost"] is True
    assert rows[2]["active_jobs"] == "PROVISIONING"

    # Fallback topology SVG renders Burst Worker Pool even when pool_nodes is empty
    nodes_mod._TOPOLOGY_SVG_CACHE.clear()
    monkeypatch.setattr(
        _topo_mod,
        "Diagram",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("no dot")),
    )
    svg_empty_pool = nodes_mod.generate_cluster_topology_svg(
        [baseline],
        scaling=ClusterScalingSnapshot(
            pool_id="pool-a1",
            pool_ids=["pool-a1"],
            pool_state=InstancePoolState(
                pool_id="pool-a1",
                provider=CspProvider.OCI,
                desired_nodes=0,
                current_nodes=0,
                ready_nodes=0,
            ),
            csp_lifecycle_state="IDLE",
            scaling_status="IDLE",
            pool_circuit={"state": "CLOSED"},
        ),
    )
    assert "Burst Worker Pool (0/0)" in svg_empty_pool
    assert "Scale-to-zero (0 nodes)" in svg_empty_pool

    svg_open = nodes_mod.generate_cluster_topology_svg([baseline], scaling=scaling)
    assert "[CIRCUIT OPEN]" in svg_open
    assert "provisioning-1" in svg_open

    # Render Burst Pool & Autoscaler status bar with operator Reconcile Now button
    labels: list[str] = []
    buttons: list[str] = []

    class _Box:
        def classes(self, *_a: object, **_k: object) -> _Box:
            return self

        def props(self, *_a: object, **_k: object) -> _Box:
            return self

        def __enter__(self) -> _Box:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    fake_ui = SimpleNamespace(
        card=lambda *_a, **_k: _Box(),
        row=lambda *_a, **_k: _Box(),
        label=lambda text="", *_a, **_k: labels.append(str(text)) or _Box(),
        button=lambda text="", *_a, **_k: buttons.append(str(text)) or _Box(),
        table=lambda *_a, **_k: _Box(),
    )
    monkeypatch.setattr(nodes_mod, "ui", fake_ui)
    monkeypatch.setattr(_board_mod, "ui", fake_ui)
    monkeypatch.setattr(_notif_mod, "ui", fake_ui)
    from typing import cast

    nodes_mod.render_burst_pool_status_bar(
        scaling,
        pipeline=cast("Any", SimpleNamespace()),
        identity=Identity(user_id="op", roles=frozenset({"operator"})),
    )
    assert any("Burst Pool: pool-a1" in lbl for lbl in labels)
    assert any("Circuit: OPEN" in lbl for lbl in labels)
    assert "Reconcile Now" in buttons


def test_scaling_render_key_ignores_volatile_timestamps() -> None:
    """Verify scaling_render_key is stable across ClusterScalingSnapshot updated_at ticks."""
    from hexaqueue_core.domain.config import CspProvider
    from hexaqueue_core.domain.pool import ClusterScalingSnapshot, InstancePoolState
    from hexaqueue_dashboard.adapters.nicegui_ui import _try_update_nodes_table_in_place
    from hexaqueue_dashboard.adapters.ui.state import ConsoleUIState

    t1 = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 2, 12, 0, 2, tzinfo=UTC)
    snap1 = ClusterScalingSnapshot(
        pool_id="pool-a1",
        pool_state=InstancePoolState(
            pool_id="pool-a1",
            provider=CspProvider.OCI,
            updated_at=t1,
        ),
        updated_at=t1,
    )
    snap2 = ClusterScalingSnapshot(
        pool_id="pool-a1",
        pool_state=InstancePoolState(
            pool_id="pool-a1",
            provider=CspProvider.OCI,
            updated_at=t2,
        ),
        updated_at=t2,
    )
    assert nodes_mod.scaling_render_key(snap1) == nodes_mod.scaling_render_key(snap2)

    class _Table:
        def __init__(self) -> None:
            self.rows: list[dict[str, object]] = []
            self.updated = False

        def update(self) -> None:
            self.updated = True

    tbl = _Table()
    pulse = NodeTelemetryPulse(
        worker_id="baseline-controller-01",
        cpu_utilization_pct=5.0,
        memory_used_mb=512,
        memory_total_mb=4096,
        scratch_used_mb=100,
        scratch_total_mb=1000,
        timestamp=t2,
    )
    state = ConsoleUIState(
        tab="nodes",
        latest_scaling=snap2,
        node_table_ref={
            "table": tbl,
            "workers": ("baseline-controller-01",),
            "scaling_key": nodes_mod.scaling_render_key(snap1),
        },
    )
    updated_in_place = _try_update_nodes_table_in_place(state, [pulse], [])
    assert updated_in_place is True
    assert tbl.updated is True

    # Fair-share tab must NOT refresh when only node_ttl / node_ts / scaling change
    import json

    from hexaqueue_dashboard.adapters.nicegui_ui import _selective_refresh_needed

    fp1 = json.dumps(
        {
            "kpi": {},
            "nodes": [["w1", 0, 5.0, 512, 0.1]],
            "node_ts": ["t1"],
            "node_ttl": [["Baseline (∞)", 58.0]],
            "scaling": None,
            "jobs_runs": {},
        }
    )
    fp2 = json.dumps(
        {
            "kpi": {},
            "nodes": [["w1", 0, 5.0, 512, 0.1]],
            "node_ts": ["t1"],
            "node_ttl": [["Baseline (∞)", 56.0]],
            "scaling": None,
            "jobs_runs": {},
        }
    )
    any_fs, _, body_fs = _selective_refresh_needed("fairshare", fp1, fp2, force=False)
    assert any_fs is False
    assert body_fs is False
    any_nodes, _, body_nodes = _selective_refresh_needed("nodes", fp1, fp2, force=False)
    assert any_nodes is True
    assert body_nodes is True


def test_render_burst_pool_status_bar_intake_paused_badge_and_toggle(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify NOT ACCEPTING NEW JOBS badge and Resume Intake button render when paused."""
    from typing import cast

    from hexaqueue_core.domain.pool import ClusterScalingSnapshot

    labels: list[str] = []
    buttons: list[str] = []
    fake_ui = SimpleNamespace(
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        label=lambda text="", *_a, **_k: labels.append(str(text)) or fake_el(),
        button=lambda text="", *_a, **_k: buttons.append(str(text)) or fake_el(),
    )
    monkeypatch.setattr(nodes_mod, "ui", fake_ui)
    monkeypatch.setattr(_board_mod, "ui", fake_ui)
    monkeypatch.setattr(_notif_mod, "ui", fake_ui)
    scaling = ClusterScalingSnapshot(
        accepting_jobs=False,
        intake_pause_reason="Pre-PAYG local fallback",
        scaling_status="IDLE",
    )
    nodes_mod.render_burst_pool_status_bar(
        scaling,
        pipeline=cast("Any", SimpleNamespace()),
        identity=Identity(user_id="op", roles=frozenset({"operator"})),
    )
    assert any(
        "NOT ACCEPTING NEW JOBS — Pre-PAYG local fallback" in lbl for lbl in labels
    )
    assert "Resume Intake" in buttons


def test_multi_pool_burst_table_and_non_strobing_provisioning(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify multi-pool burst table ordering and flicker-free in-place updates during provisioning."""
    from hexaqueue_core.domain.config import CspProvider
    from hexaqueue_core.domain.pool import (
        AutoscalerDecision,
        ClusterScalingSnapshot,
        InstancePoolState,
    )
    from hexaqueue_dashboard.adapters.nicegui_ui import _try_update_nodes_table_in_place
    from hexaqueue_dashboard.adapters.ui.state import ConsoleUIState

    snap_t1 = ClusterScalingSnapshot(
        pool_id="pool-a1",
        pool_ids=["pool-a1", "pool-a4", "pool-e5"],
        pool_state=InstancePoolState(
            pool_id="pool-a1", provider=CspProvider.OCI, desired_nodes=0, ready_nodes=0
        ),
        pool_states={
            "pool-a1": InstancePoolState(
                pool_id="pool-a1",
                provider=CspProvider.OCI,
                desired_nodes=0,
                current_nodes=0,
                ready_nodes=0,
                idle_drain_seconds=300,
            ),
            "pool-a4": InstancePoolState(
                pool_id="pool-a4",
                provider=CspProvider.OCI,
                desired_nodes=1,
                current_nodes=1,
                ready_nodes=0,
                idle_drain_seconds=180,
            ),
            "pool-e5": InstancePoolState(
                pool_id="pool-e5",
                provider=CspProvider.OCI,
                desired_nodes=1,
                current_nodes=1,
                ready_nodes=1,
                idle_drain_seconds=120,
            ),
        },
        pool_circuits={
            "pool-a1": {"state": "OPEN", "retry_after_seconds": 42.0, "trip_count": 2},
            "pool-a4": {"state": "CLOSED"},
            "pool-e5": {"state": "CLOSED"},
        },
        pool_decisions={
            "pool-a4": AutoscalerDecision(
                pool_id="pool-a4",
                action="SCALE_UP",
                current_nodes=0,
                target_nodes=1,
                pending_jobs=2,
                reason="Fallback to A4",
            ),
        },
        scaling_status="SCALING_UP",
        scale_up_elapsed_seconds=12.0,
    )
    snap_t2 = snap_t1.model_copy(
        update={
            "scale_up_elapsed_seconds": 14.0,
            "pool_circuits": {
                "pool-a1": {
                    "state": "OPEN",
                    "retry_after_seconds": 40.0,
                    "trip_count": 2,
                },
                "pool-a4": {"state": "CLOSED"},
                "pool-e5": {"state": "CLOSED"},
            },
        }
    )

    rows = nodes_mod.build_burst_pool_rows(snap_t1)
    assert [r["pool_id"] for r in rows] == ["pool-a1", "pool-a4", "pool-e5"]
    assert [r["priority"] for r in rows] == [1, 2, 3]
    assert rows[0]["circuit_state"] == "OPEN (42s) · trips=2"
    assert rows[1]["last_decision"] == "SCALE_UP — Fallback to A4"
    assert rows[2]["idle_ttl"] == "120s"

    # Ghost rows should reflect total desired across all pools (0 + 1 + 1 = 2)
    node_rows = nodes_mod.build_node_rows([], scaling=snap_t1)
    assert len(node_rows) == 2
    assert all(r["is_ghost"] is True for r in node_rows)

    # scaling_render_key must remain stable across elapsed/retry_after ticks
    assert nodes_mod.scaling_render_key(snap_t1) == nodes_mod.scaling_render_key(
        snap_t2
    )

    class _Table:
        def __init__(self) -> None:
            self.rows: list[dict[str, object]] = []
            self.updated = False

        def update(self) -> None:
            self.updated = True

    node_tbl = _Table()
    pool_tbl = _Table()
    ui_state = ConsoleUIState()
    ui_state.latest_scaling = snap_t2
    ui_state.node_table_ref = {
        "table": node_tbl,
        "pool_table": pool_tbl,
        "workers": (),
        "scaling_key": nodes_mod.scaling_render_key(snap_t1),
    }
    in_place = _try_update_nodes_table_in_place(ui_state, [], [])
    assert in_place is True
    assert node_tbl.updated is True
    assert pool_tbl.updated is True
    assert len(node_tbl.rows) == 2
    assert pool_tbl.rows[0]["circuit_state"] == "OPEN (40s) · trips=2"


def test_format_infra_logs_plain_text() -> None:
    """Verify _format_infra_logs_plain_text handles disabled and populated states."""
    from datetime import UTC, datetime

    from hexaqueue_core.domain.infra_logs import (
        InfraLogEntry,
        InfraLogQueryResult,
        InfraLogSource,
    )

    disabled_res = nodes_mod._format_infra_logs_plain_text(
        InfraLogQueryResult(enabled=False, provider="oci", status_message="disabled")
    )
    assert disabled_res == "disabled"

    entry = InfraLogEntry(
        timestamp=datetime(2026, 12, 14, 12, 0, 0, tzinfo=UTC),
        source=InfraLogSource.WORKER_JOURNAL,
        node_id="worker-a1-1",
        level="INFO",
        message="Lease acquired",
    )
    populated_res = nodes_mod._format_infra_logs_plain_text(
        InfraLogQueryResult(enabled=True, provider="oci", entries=(entry,))
    )
    assert "worker-a1-1" in populated_res
    assert "Lease acquired" in populated_res

    empty_res = nodes_mod._format_infra_logs_plain_text(
        InfraLogQueryResult(enabled=True, provider="oci", entries=())
    )
    assert "No infrastructure log entries" in empty_res


@pytest.mark.asyncio
async def test_render_infra_logs_panel_rbac_and_load(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: type[Any],
) -> None:
    """Verify _render_infra_logs_panel enforces RBAC and loads/handles errors."""
    from types import SimpleNamespace

    from hexastack_auth.domain.models import Identity

    from hexaqueue_core.domain.infra_logs import InfraLogQueryResult
    from hexaqueue_dashboard.adapters.ui.nodes_view import board as board_mod

    created: list[str] = []
    buttons: dict[str, Any] = {}
    code_el = fake_el()

    fake_ui = SimpleNamespace(
        expansion=lambda label="", **_k: created.append(str(label)) or fake_el(),
        row=lambda *_a, **_k: fake_el(),
        select=lambda value="all", **_k: fake_el(value=str(value)),
        input=lambda **_k: fake_el(value=""),
        code=lambda *_a, **_k: code_el,
        button=lambda label="", on_click=None, **_k: (
            buttons.__setitem__(str(label), on_click) or fake_el()
        ),
    )
    monkeypatch.setattr(board_mod, "ui", fake_ui)

    # No pipeline / non-admin early returns
    board_mod._render_infra_logs_panel(pipeline=None, identity=None)
    assert created == []

    class _FakePipe:
        def __init__(self, *, fail: bool = False) -> None:
            self.fail = fail

        async def get_infra_logs(self, **_k: object) -> InfraLogQueryResult:
            if self.fail:
                raise RuntimeError("boom")
            return InfraLogQueryResult(enabled=True, provider="oci", entries=())

    user_ident = Identity(user_id="frank", roles=frozenset({"user"}))
    board_mod._render_infra_logs_panel(pipeline=_FakePipe(), identity=user_ident)
    assert created == []

    admin_ident = Identity(user_id="alice", roles=frozenset({"admin"}))
    board_mod._render_infra_logs_panel(pipeline=_FakePipe(), identity=admin_ident)
    assert len(created) == 1
    await buttons["Load Infra Logs"]()
    assert "No infrastructure log entries" in code_el.content

    board_mod._render_infra_logs_panel(
        pipeline=_FakePipe(fail=True), identity=admin_ident
    )
    await buttons["Load Infra Logs"]()
    assert "Failed to query infrastructure logs: boom" in code_el.content


@pytest.mark.asyncio
async def test_render_active_nodes_table_row_events(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: type[Any],
    fake_table: type[Any],
) -> None:
    """Verify node table row click, inspect, and bastion events dispatch drawer."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
    from hexaqueue_dashboard.adapters.ui.nodes_view import board as board_mod
    from hexaqueue_dashboard.adapters.ui.state import DrawerUIState

    opened: list[tuple[str, bool]] = []
    tbl = fake_table()

    async def _fake_open(pulse: NodeTelemetryPulse, *_a: object, **kw: object) -> None:
        opened.append((pulse.worker_id, bool(kw.get("auto_launch_bastion"))))

    fake_ui = SimpleNamespace(
        table=lambda *_a, **_k: tbl,
        label=lambda *_a, **_k: fake_el(),
    )
    monkeypatch.setattr(board_mod, "ui", fake_ui)
    monkeypatch.setattr(board_mod, "open_node_inspection_drawer", _fake_open)

    pulse = NodeTelemetryPulse(
        worker_id="w-1",
        timestamp=datetime(2026, 12, 14, 12, 0, tzinfo=UTC),
        memory_total_mb=4096,
        memory_used_mb=512,
        scratch_total_mb=10240,
        scratch_used_mb=100,
    )
    board_mod._render_active_nodes_table(
        [pulse],
        [{"worker_id": "w-1", "status": "ONLINE"}],
        [],
        pipeline=None,
        identity=None,
        drawer_state=DrawerUIState(),
        metrics_history=None,
        node_table_ref={"nodes_by_id": {"w-1": pulse}, "jobs": []},
        scaling=None,
    )
    await tbl.handlers["inspect_node"](SimpleNamespace(args={"worker_id": "w-1"}))
    await tbl.handlers["rowClick"](SimpleNamespace(args=[{}, {"worker_id": "w-1"}]))
    await tbl.handlers["launch_bastion"](SimpleNamespace(args={"worker_id": "w-1"}))
    assert opened == [("w-1", False), ("w-1", False), ("w-1", True)]
