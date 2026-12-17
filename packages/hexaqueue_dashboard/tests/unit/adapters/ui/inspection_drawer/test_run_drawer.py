"""Unit tests for the unified slide-over inspection drawer and lifecycle actions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from hexastack_auth.domain.models import Identity

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState, JobStatus, TerminalOutcome
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_dashboard.adapters.ui import inspection_drawer as drawer_mod
from hexaqueue_dashboard.adapters.ui import logs_view as logs_mod
from hexaqueue_dashboard.adapters.ui.inspection_drawer import actions as _dr_actions
from hexaqueue_dashboard.adapters.ui.inspection_drawer import job_drawer as _dr_job
from hexaqueue_dashboard.adapters.ui.inspection_drawer import run_drawer as _dr_run
from hexaqueue_dashboard.adapters.ui.inspection_drawer import stats as _dr_stats
from hexaqueue_dashboard.adapters.ui.inspection_drawer import timeline as _dr_timeline
from hexaqueue_dashboard.adapters.ui.state import DrawerUIState
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.domain.models import RunSubmission
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline


@pytest.mark.asyncio
async def test_inspection_drawer_and_lifecycle_actions(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify job/run drawers, DAG navigation links, logs, and lifecycle dispatch."""
    buttons: dict[str, Any] = {}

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
        switch=lambda *_a, **_k: fake_el(),
        timer=lambda *_a, **_k: fake_el(),
        button=_cap_btn,
        html=lambda *_a, **_k: fake_el(),
        notify=lambda *_a, **_k: None,
        navigate=SimpleNamespace(reload=lambda: None, to=lambda *_a, **_k: None),
    )
    monkeypatch.setattr(drawer_mod, "ui", fake_ui)
    monkeypatch.setattr(_dr_actions, "ui", fake_ui)
    monkeypatch.setattr(_dr_job, "ui", fake_ui)
    monkeypatch.setattr(_dr_run, "ui", fake_ui)
    monkeypatch.setattr(_dr_stats, "ui", fake_ui)
    monkeypatch.setattr(_dr_timeline, "ui", fake_ui)
    monkeypatch.setattr(logs_mod, "ui", fake_ui)

    root_job = JobSpec(
        id="j-root",
        run_id="r-dag",
        name="root",
        command="echo root",
        status=JobStatus(state=JobState.PENDING),
    )
    child_job = JobSpec(
        id="j-child",
        run_id="r-dag",
        name="child",
        command="echo child",
        status=JobStatus(state=JobState.PENDING),
    )
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    run_report = await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="r-dag", name="nested-dag"),
            jobs=[root_job, child_job],
            dependencies={"j-child": ["j-root"]},
        )
    )
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))
    all_jobs = await controller.list_jobs()
    filtered_runs: list[str] = []

    await drawer_mod.open_job_inspection_drawer(
        pipeline,
        ident,
        child_job,
        run_report=run_report,
        all_jobs=all_jobs,
        on_filter_run=filtered_runs.append,
    )
    buttons["Filter Table to Run"]()
    assert filtered_runs == ["r-dag"]
    await buttons["Parent: j-root"]()
    await buttons["Child: j-child"]()
    await buttons["Inspect Run"]()
    buttons["Filter Jobs Table to Run"]()
    buttons["Cancel Run"]()
    await buttons["Confirm Cancel Run"]()

    cancelled_state = (await controller.get_job("j-root")).outcome
    assert cancelled_state == TerminalOutcome.CANCELLED

    drawer_mod.render_drawer_explain_and_logs(
        None,
        "err",
        [LogChunk(job_id="j-root", offset=0, stream="stdout", content="hello")],
        None,
    )
    drawer_mod.render_drawer_explain_and_logs(None, "err", [], "no logs")


@pytest.mark.asyncio
async def test_running_job_hides_explainability_and_completed_run_hides_cancel(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify running jobs show State Timeline without Explainability, and finished runs hide Cancel Run."""
    labels: list[str] = []
    buttons: dict[str, Any] = {}

    def _cap_label(text: str = "", *_a: object, **_k: object) -> Any:
        labels.append(str(text))
        return fake_el()

    def _cap_btn(label: str = "", *_a: object, **kwargs: Any) -> Any:
        if "on_click" in kwargs:
            buttons[label] = kwargs["on_click"]
        return fake_el()

    fake_ui = SimpleNamespace(
        dialog=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        label=_cap_label,
        switch=lambda *_a, **_k: fake_el(),
        timer=lambda *_a, **_k: fake_el(),
        button=_cap_btn,
        html=lambda *_a, **_k: fake_el(),
        notify=lambda *_a, **_k: None,
        navigate=SimpleNamespace(reload=lambda: None, to=lambda *_a, **_k: None),
    )
    monkeypatch.setattr(drawer_mod, "ui", fake_ui)
    monkeypatch.setattr(_dr_actions, "ui", fake_ui)
    monkeypatch.setattr(_dr_job, "ui", fake_ui)
    monkeypatch.setattr(_dr_run, "ui", fake_ui)
    monkeypatch.setattr(_dr_stats, "ui", fake_ui)
    monkeypatch.setattr(_dr_timeline, "ui", fake_ui)
    monkeypatch.setattr(logs_mod, "ui", fake_ui)

    running_job = JobSpec(
        id="j-run",
        run_id="r-done",
        name="running-job",
        command="echo running",
        status=JobStatus(state=JobState.RUNNING, reason="dispatched"),
        assigned_worker_id="worker-1",
    )
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    run_report = await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="r-done", name="finished-run"),
            jobs=[running_job],
        )
    )
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))

    await drawer_mod.open_job_inspection_drawer(pipeline, ident, running_job)
    has_timeline = "State Timeline" in labels
    has_explain = "Scheduler Explainability" in labels
    has_worker_entry = any("worker-1" in lbl for lbl in labels)
    assert has_timeline is True
    assert has_explain is False
    assert has_worker_entry is True

    buttons.clear()
    finished_report = run_report.model_copy(
        update={"pending_jobs": 0, "running_jobs": 0, "completed_jobs": 1}
    )
    await drawer_mod.open_run_inspection_drawer(
        pipeline, ident, finished_report, [running_job]
    )
    has_cancel_run = "Cancel Run" in buttons
    has_run_log = "Run Event Log" in labels
    assert has_cancel_run is False
    assert has_run_log is True

    # Exercise live in-place drawer refresh for both job and run drawers
    html_calls: list[str] = []
    fake_ui.html = lambda markup, **_k: html_calls.append(str(markup)) or fake_el()
    drawer_state = DrawerUIState(host=fake_el())
    pending_job = running_job.model_copy(
        update={"status": JobStatus(state=JobState.PENDING)}
    )
    await drawer_mod.open_job_inspection_drawer(
        pipeline, ident, pending_job, drawer_state=drawer_state
    )
    assert drawer_state.active is not None
    await drawer_mod.refresh_active_drawer(
        pipeline, ident, drawer_state, [running_job], [finished_report]
    )
    has_running_badge = any("RUNNING" in h for h in html_calls)
    assert has_running_badge is True

    await drawer_mod.open_run_inspection_drawer(
        pipeline, ident, finished_report, [running_job], drawer_state=drawer_state
    )
    await drawer_mod.refresh_active_drawer(
        pipeline, ident, drawer_state, [running_job], [finished_report]
    )


@pytest.mark.asyncio
async def test_group_drawer_and_cascade_cancel_dialogs(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify Group Inspection Drawer, Cancel Group dialog, and Cancel Job + cascade dialog."""
    buttons: dict[str, Any] = {}
    labels: list[str] = []
    switches: list[Any] = []
    html_calls: list[str] = []

    def _cap_btn(label: str = "", *_a: object, **kwargs: Any) -> Any:
        if "on_click" in kwargs:
            buttons[label] = kwargs["on_click"]
        return fake_el()

    def _cap_switch(text: str = "", **_k: Any) -> Any:
        el = fake_el()
        el.value = True
        switches.append(el)
        return el

    fake_ui = SimpleNamespace(
        dialog=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        label=lambda msg="", *_a, **_k: labels.append(str(msg)) or fake_el(),
        switch=_cap_switch,
        timer=lambda *_a, **_k: fake_el(),
        button=_cap_btn,
        html=lambda markup, **_k: html_calls.append(str(markup)) or fake_el(),
        notify=lambda *_a, **_k: None,
        navigate=SimpleNamespace(reload=lambda: None, to=lambda *_a, **_k: None),
    )
    monkeypatch.setattr(drawer_mod, "ui", fake_ui)
    monkeypatch.setattr(_dr_actions, "ui", fake_ui)
    monkeypatch.setattr(_dr_job, "ui", fake_ui)
    monkeypatch.setattr(_dr_run, "ui", fake_ui)
    monkeypatch.setattr(_dr_stats, "ui", fake_ui)
    monkeypatch.setattr(_dr_timeline, "ui", fake_ui)
    monkeypatch.setattr(logs_mod, "ui", fake_ui)

    j_p = JobSpec(
        id="j-gp-1",
        run_id="r-gd",
        name="parent",
        command="echo 1",
        group_path=("packages", "core"),
    )
    j_c = JobSpec(
        id="j-gp-2",
        run_id="r-gd",
        name="child",
        command="echo 2",
        group_path=("packages", "core"),
    )
    j_indep = JobSpec(
        id="j-gp-2b",
        run_id="r-gd",
        name="core-indep",
        command="echo 2b",
        group_path=("packages", "core"),
    )
    j_sib = JobSpec(
        id="j-gp-3",
        run_id="r-gd",
        name="sibling",
        command="echo 3",
        group_path=("packages", "cli"),
    )
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    run_report = await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="r-gd", name="group-drawer-run"),
            jobs=[j_p, j_c, j_indep, j_sib],
            dependencies={"j-gp-2": ["j-gp-1"]},
        )
    )
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))
    drawer_state = DrawerUIState(host=fake_el())
    filtered_values: list[str] = []
    mutated = 0

    async def _on_mutated() -> None:
        nonlocal mutated
        mutated += 1

    # 1. Open job drawer on j_p (has 1 active dependent) -> Kill Job opens cascade dialog
    all_jobs = await controller.list_jobs()
    await drawer_mod.open_job_inspection_drawer(
        pipeline,
        ident,
        j_p,
        run_report=run_report,
        all_jobs=all_jobs,
        on_mutated=_on_mutated,
        drawer_state=drawer_state,
    )
    await buttons["Kill Job"]()
    assert "Confirm Cancel Job" in buttons
    # Toggle switch False first -> single job only, confirm dialog keeps cascade toggle accurate
    switches[-1].value = False
    await buttons["Confirm Cancel Job"]()
    p_after = await controller.get_job("j-gp-1")
    c_after = await controller.get_job("j-gp-2")
    assert p_after.outcome == TerminalOutcome.CANCELLED
    assert c_after.outcome is None
    assert mutated == 1

    # 2. Open Group Inspection Drawer, filter to group, refresh in place, and cancel group
    buttons.clear()
    labels.clear()
    await drawer_mod.open_group_inspection_drawer(
        pipeline,
        ident,
        run_report,
        ("packages", "core"),
        await controller.list_jobs(),
        on_mutated=_on_mutated,
        on_filter_run=filtered_values.append,
        drawer_state=drawer_state,
    )
    assert any("Group: packages/core" in lbl for lbl in labels)

    # Refresh active group drawer in place before filter closes it
    assert drawer_state.active is not None
    assert drawer_state.active.kind == "group"
    await drawer_mod.refresh_active_drawer(
        pipeline,
        ident,
        drawer_state,
        await controller.list_jobs(),
        [run_report],
        on_mutated=_on_mutated,
        on_filter_run=filtered_values.append,
    )

    buttons["Filter Jobs Table to Group"]()
    assert filtered_values == ["r-gd:packages/core"]

    buttons["Cancel Group"]()
    assert "Confirm Cancel Group" in buttons
    await buttons["Confirm Cancel Group"]()
    indep_final = await controller.get_job("j-gp-2b")
    sib_final = await controller.get_job("j-gp-3")
    assert indep_final.outcome == TerminalOutcome.CANCELLED
    assert sib_final.outcome is None
    assert mutated == 2


def test_compute_jobs_stats_distributions_and_edge_cases() -> None:
    """Verify _compute_jobs_stats on empty, pending-only, mixed, and missing-timestamp jobs."""
    empty_stats = drawer_mod._compute_jobs_stats([])
    assert empty_stats.total == 0
    assert empty_stats.completed == 0
    assert empty_stats.pending == 0
    assert empty_stats.pending_time.count == 0
    assert empty_stats.pending_time.min_seconds is None
    assert empty_stats.run_time.count == 0
    assert empty_stats.run_time.max_seconds is None

    base = datetime(2026, 12, 5, 12, 0, 0, tzinfo=UTC)
    now = base + timedelta(seconds=100)

    # Pending-only jobs
    pending_jobs = [
        JobSpec(
            id="p1",
            run_id="r1",
            name="p1",
            command="echo 1",
            status=JobStatus(state=JobState.PENDING),
            created_at=base + timedelta(seconds=60),
            updated_at=base + timedelta(seconds=60),
        ),
        JobSpec(
            id="p2",
            run_id="r1",
            name="p2",
            command="echo 2",
            status=JobStatus(state=JobState.BLOCKED, reason="Administratively held"),
            created_at=base + timedelta(seconds=80),
            updated_at=base + timedelta(seconds=85),
        ),
    ]
    pending_stats = drawer_mod._compute_jobs_stats(pending_jobs, now=now)
    assert pending_stats.total == 2
    assert pending_stats.pending == 2
    assert pending_stats.active == 2
    assert pending_stats.pending_time.count == 2
    assert pending_stats.pending_time.min_seconds == pytest.approx(20.0)
    assert pending_stats.pending_time.max_seconds == pytest.approx(40.0)
    assert pending_stats.pending_time.avg_seconds == pytest.approx(30.0)
    assert pending_stats.pending_time.median_seconds == pytest.approx(30.0)
    assert pending_stats.run_time.count == 0

    # Mixed completed, running, failed, cancelled, and missing-timestamp jobs
    mixed_jobs = [
        JobSpec(
            id="m-done",
            run_id="r2",
            name="done",
            command="echo ok",
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
            created_at=base,
            running_at=base + timedelta(seconds=10),
            completed_at=base + timedelta(seconds=40),
            updated_at=base + timedelta(seconds=40),
        ),
        JobSpec(
            id="m-fail",
            run_id="r2",
            name="fail",
            command="false",
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.FAILED),
            created_at=base,
            running_at=base + timedelta(seconds=20),
            completed_at=base + timedelta(seconds=70),
            updated_at=base + timedelta(seconds=70),
        ),
        JobSpec(
            id="m-run",
            run_id="r2",
            name="run",
            command="sleep 10",
            status=JobStatus(state=JobState.RUNNING),
            created_at=base + timedelta(seconds=10),
            running_at=base + timedelta(seconds=40),
            updated_at=base + timedelta(seconds=40),
        ),
        JobSpec(
            id="m-cancel-missing",
            run_id="r2",
            name="cancel-missing",
            command="echo cancel",
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.CANCELLED),
            # Naive datetime + missing running_at/completed_at should not crash
            created_at=base.replace(tzinfo=None),
            updated_at=base.replace(tzinfo=None) + timedelta(seconds=5),
        ),
        JobSpec(
            id="m-pend",
            run_id="r2",
            name="pend",
            command="echo wait",
            status=JobStatus(state=JobState.PENDING),
            created_at=base + timedelta(seconds=50),
            updated_at=base + timedelta(seconds=50),
        ),
    ]
    mixed_stats = drawer_mod._compute_jobs_stats(mixed_jobs, now=now)
    assert mixed_stats.total == 5
    assert mixed_stats.completed == 1
    assert mixed_stats.failed == 1
    assert mixed_stats.running == 1
    assert mixed_stats.cancelled == 1
    assert mixed_stats.pending == 1
    assert mixed_stats.active == 2
    # Pending samples: 10 (m-done), 20 (m-fail), 30 (m-run), 50 (m-pend) -> sorted [10, 20, 30, 50]
    assert mixed_stats.pending_time.count == 4
    assert mixed_stats.pending_time.min_seconds == pytest.approx(10.0)
    assert mixed_stats.pending_time.avg_seconds == pytest.approx(27.5)
    assert mixed_stats.pending_time.median_seconds == pytest.approx(25.0)
    assert mixed_stats.pending_time.p95_seconds == pytest.approx(47.0)
    assert mixed_stats.pending_time.max_seconds == pytest.approx(50.0)
    # Run samples: 30 (m-done), 50 (m-fail), 60 (m-run at now=base+100) -> sorted [30, 50, 60]
    assert mixed_stats.run_time.count == 3
    assert mixed_stats.run_time.min_seconds == pytest.approx(30.0)
    assert mixed_stats.run_time.median_seconds == pytest.approx(50.0)
    assert mixed_stats.run_time.max_seconds == pytest.approx(60.0)


@pytest.mark.asyncio
async def test_run_and_group_drawers_render_status_counts_and_time_stats(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify Run and Group slide-overs render job status counts and pending/run time stats."""
    labels: list[str] = []
    html_blocks: list[str] = []

    def _cap_label(text: str = "", *_a: object, **_k: object) -> Any:
        labels.append(str(text))
        return fake_el()

    def _cap_html(content: str = "", *_a: object, **_k: object) -> Any:
        html_blocks.append(str(content))
        return fake_el()

    fake_ui = SimpleNamespace(
        dialog=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        label=_cap_label,
        switch=lambda *_a, **_k: fake_el(),
        timer=lambda *_a, **_k: fake_el(),
        button=lambda *_a, **_k: fake_el(),
        html=_cap_html,
        notify=lambda *_a, **_k: None,
        navigate=SimpleNamespace(reload=lambda: None, to=lambda *_a, **_k: None),
    )
    monkeypatch.setattr(drawer_mod, "ui", fake_ui)
    monkeypatch.setattr(_dr_actions, "ui", fake_ui)
    monkeypatch.setattr(_dr_job, "ui", fake_ui)
    monkeypatch.setattr(_dr_run, "ui", fake_ui)
    monkeypatch.setattr(_dr_stats, "ui", fake_ui)
    monkeypatch.setattr(_dr_timeline, "ui", fake_ui)
    monkeypatch.setattr(logs_mod, "ui", fake_ui)

    base = datetime.now(UTC) - timedelta(seconds=60)
    jobs = [
        JobSpec(
            id="j-stats-1",
            run_id="r-stats",
            name="done-job",
            command="echo 1",
            group_path=("pkg", "unit"),
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
            created_at=base,
            running_at=base + timedelta(seconds=5),
            completed_at=base + timedelta(seconds=20),
            updated_at=base + timedelta(seconds=20),
        ),
        JobSpec(
            id="j-stats-2",
            run_id="r-stats",
            name="pend-job",
            command="echo 2",
            group_path=("pkg", "unit"),
            status=JobStatus(state=JobState.PENDING),
            created_at=base + timedelta(seconds=10),
            updated_at=base + timedelta(seconds=10),
        ),
    ]
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    run_report = await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="r-stats", name="stats-run"),
            jobs=jobs,
        )
    )
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))

    await drawer_mod.open_run_inspection_drawer(pipeline, ident, run_report, jobs)
    assert any("Job Status & Timing Summary (Total: 2)" in lbl for lbl in labels)
    assert any(lbl.startswith("Pending Time: min ") for lbl in labels)
    assert any(lbl.startswith("Run Time: min ") for lbl in labels)
    assert any("Completed: 1" in block for block in html_blocks)
    assert any("Pending: 1" in block for block in html_blocks)

    labels.clear()
    html_blocks.clear()
    await drawer_mod.open_group_inspection_drawer(
        pipeline, ident, run_report, ("pkg", "unit"), jobs
    )
    assert any("Job Status & Timing Summary (Total: 2)" in lbl for lbl in labels)
    assert any(lbl.startswith("Pending Time: min ") for lbl in labels)
    assert any(lbl.startswith("Run Time: min ") for lbl in labels)
    assert any("Completed: 1" in block for block in html_blocks)
    assert any("Cancelled: 0" in block for block in html_blocks)
