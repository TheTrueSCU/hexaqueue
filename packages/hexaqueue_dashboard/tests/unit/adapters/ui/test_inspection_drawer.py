"""Unit tests for the unified slide-over inspection drawer and lifecycle actions."""

from __future__ import annotations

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
