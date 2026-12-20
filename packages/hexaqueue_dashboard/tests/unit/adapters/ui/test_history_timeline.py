"""Unit tests for History Explorer Gantt activity timeline builder and renderer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from hexastack_auth.domain.models import Identity

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.job import JobLifecycleEvent, JobSpec
from hexaqueue_core.domain.lifecycle import (
    JobState,
    JobStatus,
    RunState,
    TerminalOutcome,
)
from hexaqueue_dashboard.adapters.ui import history_timeline as tl_mod
from hexaqueue_dashboard.adapters.ui.state import DrawerUIState, HistoryUIState
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.domain.models import RunStatusReport
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline


def test_timeline_default_date_window() -> None:
    """Verify default timeline date window spans the past 48 hours."""
    ref = datetime(2026, 12, 6, 15, 0, 0, tzinfo=UTC)
    d_from, d_to = tl_mod.timeline_default_date_window(ref)
    assert d_from == "2026-12-04"
    assert d_to == "2026-12-06"


def test_build_job_timeline_segments_events_and_legacy_fallback() -> None:
    """Verify multi-segment lifecycle encoding with holds, preemptions, and legacy fallback."""
    t0 = datetime(2026, 12, 6, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(seconds=30)
    t2 = t1 + timedelta(seconds=45)
    t3 = t2 + timedelta(seconds=60)
    t4 = t3 + timedelta(seconds=15)
    t5 = t4 + timedelta(seconds=90)

    job_with_events = JobSpec(
        id="job-ev-1",
        run_id="run-1",
        name="train-step",
        command="python train.py",
        assigned_worker_id="worker-e5-1",
        created_at=t0,
        running_at=t1,
        completed_at=t5,
        updated_at=t5,
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
        lifecycle_events=[
            JobLifecycleEvent(state=JobState.PENDING, timestamp=t0),
            JobLifecycleEvent(
                state=JobState.RUNNING, timestamp=t1, worker_id="worker-a4-1"
            ),
            JobLifecycleEvent(
                state=JobState.PENDING,
                timestamp=t2,
                reason="Preempted by higher priority run",
            ),
            JobLifecycleEvent(
                state=JobState.BLOCKED, timestamp=t3, reason="Administratively held"
            ),
            JobLifecycleEvent(
                state=JobState.RUNNING, timestamp=t4, worker_id="worker-e5-1"
            ),
            JobLifecycleEvent(
                state=JobState.DONE,
                timestamp=t5,
                outcome=TerminalOutcome.COMPLETED,
                worker_id="worker-e5-1",
            ),
        ],
    )
    res = tl_mod.build_job_timeline_segments(job_with_events)
    kinds = [s["kind"] for s in res["segments"]]
    assert kinds == ["pending", "running", "pending", "hold", "running"]
    assert len(res["preemptions"]) == 1
    assert res["terminal"]["outcome"] == "COMPLETED"
    assert res["stats"]["pending_s"] == 90.0
    assert res["stats"]["run_s"] == 135.0
    assert res["stats"]["hold_s"] == 15.0
    assert res["stats"]["hold_count"] == 1
    assert res["stats"]["preempt_count"] == 1
    assert res["stats"]["workers"] == ["worker-a4-1", "worker-e5-1"]

    # Legacy record without lifecycle_events falls back to created_at/started_at/completed_at
    legacy_job = JobSpec(
        id="job-leg-1",
        run_id="run-1",
        name="legacy-step",
        command="echo ok",
        assigned_worker_id="worker-a1-1",
        created_at=t0,
        running_at=t1,
        completed_at=t3,
        updated_at=t3,
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.FAILED),
    )
    leg_res = tl_mod.build_job_timeline_segments(legacy_job)
    assert [s["kind"] for s in leg_res["segments"]] == ["pending", "running"]
    assert leg_res["terminal"]["outcome"] == "FAILED"
    assert leg_res["stats"]["pending_s"] == 30.0
    assert leg_res["stats"]["run_s"] == 105.0


def test_build_history_timeline_option_groups_runs_and_series() -> None:
    """Verify ECharts option groups jobs by run_id with alternating bands and dataZoom."""
    t0 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)
    jobs = [
        JobSpec(
            id="job-1",
            run_id="run-alpha",
            name="build",
            command="make build",
            created_at=t0,
            running_at=t0 + timedelta(seconds=10),
            completed_at=t0 + timedelta(seconds=40),
            updated_at=t0 + timedelta(seconds=40),
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
        ),
        JobSpec(
            id="job-2",
            run_id="run-beta",
            name="test",
            command="pytest",
            created_at=t0 + timedelta(minutes=5),
            updated_at=t0 + timedelta(minutes=6),
            status=JobStatus(state=JobState.PENDING),
        ),
    ]
    runs = [
        RunStatusReport(
            run_id="run-alpha",
            state=RunState.DONE,
            total_jobs=1,
            completed_jobs=1,
            running_jobs=0,
            pending_jobs=0,
            failed_jobs=0,
            created_at=t0,
        ),
        RunStatusReport(
            run_id="run-beta",
            state=RunState.SUBMITTED,
            total_jobs=1,
            completed_jobs=0,
            running_jobs=0,
            pending_jobs=1,
            failed_jobs=0,
            created_at=t0 + timedelta(minutes=5),
        ),
    ]
    opt = tl_mod.build_history_timeline_option(
        jobs, runs, now=t0 + timedelta(minutes=10)
    )
    assert opt["xAxis"]["type"] == "time"
    assert len(opt["dataZoom"]) == 2
    assert len(opt["yAxis"]["data"]) == 2
    lifecycle_series = opt["series"][0]
    assert lifecycle_series["type"] == "custom"
    mark_areas = lifecycle_series["markArea"]["data"]
    assert len(mark_areas) == 2
    assert mark_areas[0][0]["meta"]["run_id"] == "run-beta"
    assert mark_areas[1][0]["meta"]["run_id"] == "run-alpha"
    assert len(opt["series"][2]["data"]) == 1  # job-1 terminal marker


@pytest.mark.asyncio
async def test_render_history_timeline_tab_and_click_handlers(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify timeline rendering, run chips, and job/run click handlers."""
    t0 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=UTC)
    job = JobSpec(
        id="job-click-1",
        run_id="run-click-1",
        name="lint",
        command="ruff check",
        created_at=t0,
        running_at=t0 + timedelta(seconds=5),
        completed_at=t0 + timedelta(seconds=25),
        updated_at=t0 + timedelta(seconds=25),
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
    )
    run = RunStatusReport(
        run_id="run-click-1",
        state=RunState.DONE,
        total_jobs=1,
        completed_jobs=1,
        running_jobs=0,
        pending_jobs=0,
        failed_jobs=0,
        created_at=t0,
    )

    opened_jobs: list[str] = []
    opened_runs: list[str] = []
    chart_handlers: dict[str, Any] = {}

    async def _fake_open_job(
        _pipeline: object,
        _identity: object,
        target_job: JobSpec,
        **_kwargs: object,
    ) -> None:
        opened_jobs.append(target_job.id)

    async def _fake_open_run(
        _pipeline: object,
        _identity: object,
        target_run: RunStatusReport,
        **_kwargs: object,
    ) -> None:
        opened_runs.append(target_run.run_id)

    def _fake_echart(
        _opt: dict[str, Any],
        on_point_click: Any = None,
        on_click: Any = None,
    ) -> Any:
        chart_handlers["on_point_click"] = on_point_click
        chart_handlers["on_click"] = on_click
        return fake_el()

    fake_ui = SimpleNamespace(
        row=lambda *_a, **_k: fake_el(),
        label=lambda *_a, **_k: fake_el(),
        button=lambda *_a, **_k: fake_el(),
        echart=_fake_echart,
    )
    monkeypatch.setattr(tl_mod, "ui", fake_ui)
    monkeypatch.setattr(tl_mod, "open_job_inspection_drawer", _fake_open_job)
    monkeypatch.setattr(tl_mod, "open_run_inspection_drawer", _fake_open_run)

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="alice", roles=frozenset({"admin"}))

    tl_mod.render_history_timeline_tab(
        pipeline,
        ident,
        [job],
        [job],
        [run],
        DrawerUIState(),
    )
    await chart_handlers["on_point_click"](
        SimpleNamespace(
            data={"meta": {"job_id": "job-click-1", "run_id": "run-click-1"}}
        )
    )
    await chart_handlers["on_click"](
        SimpleNamespace(data={"meta": {"run_id": "run-click-1"}})
    )
    assert opened_jobs == ["job-click-1"]
    assert opened_runs == ["run-click-1"]

    # Also verify HistoryView switches to timeline with default 48h window
    from hexaqueue_dashboard.adapters.ui.history_view import analytics as hv_analytics
    from hexaqueue_dashboard.adapters.ui.history_view import section as hv_section
    from hexaqueue_dashboard.adapters.ui.history_view import tables as hv_tables

    buttons: list[str] = []
    hv_ui = SimpleNamespace(
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        label=lambda *_a, **_k: fake_el(),
        input=lambda *_a, **_k: fake_el(),
        select=lambda *_a, **_k: fake_el(),
        button=lambda text="", *_a, **_k: buttons.append(str(text)) or fake_el(),
    )
    monkeypatch.setattr(hv_analytics, "ui", hv_ui)
    monkeypatch.setattr(hv_tables, "ui", hv_ui)
    monkeypatch.setattr(hv_section, "ui", hv_ui)
    state = HistoryUIState(kind="timeline")
    hv_section.render_history_section(pipeline, ident, [run], [job], state)
    assert "Timeline" in buttons
    assert state.date_from != ""
    assert state.date_to != ""


def test_build_history_timeline_option_caps_runs_and_adds_y_zoom(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify default max_runs cap prevents 100-run squishing and >25 jobs adds Y dataZoom."""
    base = datetime(2026, 12, 6, 10, 0, 0, tzinfo=UTC)
    jobs: list[JobSpec] = []
    runs: list[RunStatusReport] = []
    for r_idx in range(15):
        rid = f"run-{r_idx:02d}"
        t_start = base + timedelta(minutes=r_idx * 10)
        for j_idx in range(3):
            jobs.append(
                JobSpec(
                    id=f"job-{r_idx:02d}-{j_idx}",
                    run_id=rid,
                    name=f"step-{j_idx}",
                    command="echo ok",
                    created_at=t_start,
                    running_at=t_start + timedelta(seconds=5),
                    completed_at=t_start + timedelta(seconds=30),
                    updated_at=t_start + timedelta(seconds=30),
                    status=JobStatus(
                        state=JobState.DONE, outcome=TerminalOutcome.COMPLETED
                    ),
                )
            )
        runs.append(
            RunStatusReport(
                run_id=rid,
                name=rid,
                state=RunState.DONE,
                total_jobs=3,
                completed_jobs=3,
                pending_jobs=0,
                running_jobs=0,
                failed_jobs=0,
                created_at=t_start,
            )
        )

    opt = tl_mod.build_history_timeline_option(jobs, runs)
    # Default max_runs=10 -> 10 * 3 = 30 jobs (capped from 15 runs), with vertical dataZoom
    assert len(opt["yAxis"]["data"]) == 30
    y_zooms = [z for z in opt["dataZoom"] if z.get("yAxisIndex") == 0]
    assert len(y_zooms) == 2

    # Also verify render_history_timeline_tab renders truncation banner and Load More button when >10 runs
    labels: list[str] = []
    buttons_created: list[tuple[str, Any]] = []

    class _FakeEl:
        def classes(self, *_a: object, **_k: object) -> _FakeEl:
            return self

        def props(self, *_a: object, **_k: object) -> _FakeEl:
            return self

        def style(self, *_a: object, **_k: object) -> _FakeEl:
            return self

        def __enter__(self) -> _FakeEl:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    def _capture_button(text: str = "", on_click: Any = None, **_k: object) -> _FakeEl:
        buttons_created.append((str(text), on_click))
        return _FakeEl()

    monkeypatch_ui = SimpleNamespace(
        row=lambda *_a, **_k: _FakeEl(),
        label=lambda text="", *_a, **_k: labels.append(str(text)) or _FakeEl(),
        button=_capture_button,
        echart=lambda *_a, **_k: _FakeEl(),
    )
    monkeypatch.setattr(tl_mod, "ui", monkeypatch_ui)
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="alice", roles=frozenset({"admin"}))
    hist_state = HistoryUIState(kind="timeline")
    refreshed: list[bool] = []
    tl_mod.render_history_timeline_tab(
        pipeline,
        ident,
        jobs,
        jobs,
        runs,
        DrawerUIState(),
        history_state=hist_state,
        on_refresh=lambda: refreshed.append(True),
    )
    assert any("Showing latest 10 of 15 runs" in lbl for lbl in labels)
    load_more = [cb for txt, cb in buttons_created if "Load More Runs" in txt]
    assert len(load_more) == 1
    load_more[0]()
    assert hist_state.timeline_run_limit == 20
    assert refreshed == [True]

    # RenderItem JS must not reference global `echarts` (ESM-only in NiceGUI 4)
    assert "echarts." not in tl_mod._RENDER_GANTT_ITEM_JS

    # Single RUNNING lifecycle event still prepends pending segment from created_at
    single_ev_job = JobSpec(
        id="job-single-ev",
        run_id="run-01",
        name="single-ev",
        command="echo ok",
        created_at=base,
        running_at=base + timedelta(seconds=20),
        completed_at=base + timedelta(seconds=50),
        updated_at=base + timedelta(seconds=50),
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
        lifecycle_events=[
            JobLifecycleEvent(
                state=JobState.RUNNING,
                timestamp=base + timedelta(seconds=20),
                worker_id="w-1",
            )
        ],
    )
    seg_res = tl_mod.build_job_timeline_segments(single_ev_job)
    assert [s["kind"] for s in seg_res["segments"]] == ["pending", "running"]
    assert seg_res["stats"]["pending_s"] == 20.0
    assert seg_res["stats"]["run_s"] == 30.0


def test_dashboard_static_js_syntax_and_unit_tests() -> None:
    """Verify standalone dashboard JS files pass `node --check` and `node --test`."""
    import shutil
    import subprocess
    from pathlib import Path

    from hexaqual.infra.workspace import get_package_directory, get_repo_root

    node = shutil.which("node")
    if node is None:
        pytest.skip("node binary not available in PATH")

    pkg_dir = get_package_directory(
        "hexaqueue_dashboard", get_repo_root(Path(__file__))
    )
    static_src = pkg_dir / "src" / "hexaqueue_dashboard" / "adapters" / "static"
    js_test = (
        pkg_dir
        / "tests"
        / "unit"
        / "adapters"
        / "static"
        / "test_history_timeline.test.js"
    )

    for js_file in sorted(static_src.glob("*.js")):
        check = subprocess.run(
            [node, "--check", str(js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert check.returncode == 0, f"JS syntax error in {js_file}: {check.stderr}"

    res = subprocess.run(
        [node, "--test", str(js_test)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"JS unit tests failed:\n{res.stdout}\n{res.stderr}"


def test_build_history_timeline_option_includes_maintenance_red_band() -> None:
    """Verify cluster maintenance windows render as translucent red vertical markArea bands."""
    base = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    job = JobSpec(
        id="job-maint-1",
        run_id="run-maint-1",
        name="build",
        command="true",
        created_at=base,
        updated_at=base + timedelta(minutes=5),
    )
    option = tl_mod.build_history_timeline_option(
        [job],
        [],
        now=base + timedelta(minutes=10),
        maintenance_windows=[
            {
                "started_at": "2026-12-19T10:02:00+00:00",
                "ended_at": "2026-12-19T10:03:00+00:00",
                "mode": "drain",
                "reason": "upgrade",
            }
        ],
    )
    mark_data = option["series"][0]["markArea"]["data"]
    maint_bands = [
        band
        for band in mark_data
        if band[0].get("meta", {}).get("kind") == "maintenance"
    ]
    assert len(maint_bands) == 1
    assert maint_bands[0][0]["itemStyle"]["color"] == "rgba(239, 68, 68, 0.16)"
    assert maint_bands[0][1]["xAxis"] > maint_bands[0][0]["xAxis"]
