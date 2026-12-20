"""Unit tests for sortable, filterable Jobs table and KPI helpers."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from hexastack_auth.domain.models import Identity

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState, JobStatus, TerminalOutcome
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_dashboard.adapters.ui import inspection_drawer as drawer_mod
from hexaqueue_dashboard.adapters.ui import jobs_table as jobs_mod
from hexaqueue_dashboard.adapters.ui import logs_view as logs_mod
from hexaqueue_dashboard.adapters.ui.inspection_drawer import actions as _dr_actions
from hexaqueue_dashboard.adapters.ui.inspection_drawer import job_drawer as _dr_job
from hexaqueue_dashboard.adapters.ui.inspection_drawer import run_drawer as _dr_run
from hexaqueue_dashboard.adapters.ui.inspection_drawer import stats as _dr_stats
from hexaqueue_dashboard.adapters.ui.inspection_drawer import timeline as _dr_timeline
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.domain.models import RunSubmission
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline


class _FakeTable:
    def __init__(self, events: dict[str, Any]) -> None:
        self._events = events

    def classes(self, *_args: object) -> _FakeTable:
        return self

    def props(self, *_args: object) -> _FakeTable:
        return self

    def add_slot(self, *_args: object, **_kwargs: object) -> None:
        return None

    def on(self, event_name: str, handler: Any) -> None:
        self._events[event_name] = handler


@pytest.mark.asyncio
async def test_jobs_table_filtering_kpis_and_events(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify job filtering, KPI counts, row building, and table lifecycle events."""
    events: dict[str, Any] = {}
    dialog_btns: dict[str, Any] = {}

    def _cap_btn(label: str = "", *_a: object, **kwargs: Any) -> Any:
        if "on_click" in kwargs:
            dialog_btns[label] = kwargs["on_click"]
        return fake_el()

    fake_ui = SimpleNamespace(
        label=lambda *_a, **_k: fake_el(),
        table=lambda *_a, **_k: _FakeTable(events),
        dialog=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        switch=lambda *_a, **_k: fake_el(),
        timer=lambda *_a, **_k: fake_el(),
        button=_cap_btn,
        html=lambda *_a, **_k: fake_el(),
        notify=lambda *_a, **_k: None,
        navigate=SimpleNamespace(reload=lambda: None, to=lambda *_a, **_k: None),
    )
    monkeypatch.setattr(jobs_mod, "ui", fake_ui)
    monkeypatch.setattr(drawer_mod, "ui", fake_ui)
    monkeypatch.setattr(_dr_actions, "ui", fake_ui)
    monkeypatch.setattr(_dr_job, "ui", fake_ui)
    monkeypatch.setattr(_dr_run, "ui", fake_ui)
    monkeypatch.setattr(_dr_stats, "ui", fake_ui)
    monkeypatch.setattr(_dr_timeline, "ui", fake_ui)
    monkeypatch.setattr(logs_mod, "ui", fake_ui)

    p_job = JobSpec(
        id="j-pend",
        run_id="r-1",
        name="pend",
        command="echo 1",
        status=JobStatus(state=JobState.PENDING),
    )
    r_job = JobSpec(
        id="j-run",
        run_id="r-2",
        name="run",
        command="echo 2",
        status=JobStatus(state=JobState.RUNNING),
    )
    d_job = JobSpec(
        id="j-done",
        run_id="r-2",
        name="done",
        command="echo 3",
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
    )

    kpis_all = jobs_mod.compute_filtered_kpi_counts([p_job, r_job, d_job])
    assert kpis_all == (3, 1, 1, False)
    kpis_r2 = jobs_mod.compute_filtered_kpi_counts(
        [p_job, r_job, d_job], search_text="r-2"
    )
    assert kpis_r2 == (2, 1, 0, True)

    rows = jobs_mod.build_job_rows([p_job, r_job, d_job])
    assert rows[0]["can_hold"] is True
    assert rows[2]["can_cancel"] is False
    r0_rank = rows[0]["status_rank"]
    r1_rank = rows[1]["status_rank"]
    r2_rank = rows[2]["status_rank"]
    assert isinstance(r0_rank, int)
    assert isinstance(r1_rank, int)
    assert isinstance(r2_rank, int)
    assert r1_rank < r0_rank < r2_rank

    sorted_asc = jobs_mod.sort_job_rows(rows, "status", False)
    assert [r["status"] for r in sorted_asc] == ["RUNNING", "PENDING", "COMPLETED"]
    sorted_desc = jobs_mod.sort_job_rows(rows, "status", True)
    assert [r["status"] for r in sorted_desc] == ["COMPLETED", "PENDING", "RUNNING"]

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    await controller.submit_run(
        RunSubmission(run_spec=RunSpec(id="r-1", name="run-1"), jobs=[p_job])
    )
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))

    mutated = 0

    async def _on_mutated() -> None:
        nonlocal mutated
        mutated += 1

    pagination: dict[str, Any] = {
        "rowsPerPage": 15,
        "sortBy": "job_id",
        "descending": False,
    }
    await jobs_mod.render_jobs_section(
        pipeline,
        ident,
        jobs=[p_job],
        on_mutated=_on_mutated,
        pagination_state=pagination,
    )
    events["update:pagination"](
        SimpleNamespace(args={"sortBy": "status", "descending": True, "page": 2})
    )
    assert pagination["sortBy"] == "status"
    assert pagination["descending"] is True
    await events["inspect_job"](SimpleNamespace(args={"job_id": "j-pend"}))
    await events["rowClick"](SimpleNamespace(args=[None, {"job_id": "j-pend"}, 0]))
    await events["hold_job"](SimpleNamespace(args={"job_id": "j-pend"}))
    await events["release_job"](SimpleNamespace(args={"job_id": "j-pend"}))
    await events["cancel_job"](SimpleNamespace(args={"job_id": "j-pend"}))
    events["cancel_run"](SimpleNamespace(args={"run_id": "r-1"}))
    await dialog_btns["Confirm Cancel Run"]()
    assert mutated == 4


@pytest.mark.asyncio
async def test_jobs_table_group_prefix_filter_and_cascade_cancel_dialog(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify filter_jobs matches group prefixes and row kill confirms cascade dependents."""
    j_core = JobSpec(
        id="j-f-core",
        run_id="r-grp",
        name="core-unit",
        command="echo 1",
        group_path=("packages", "core", "unit"),
        status=JobStatus(state=JobState.PENDING),
    )
    j_cli = JobSpec(
        id="j-f-cli",
        run_id="r-grp",
        name="cli-unit",
        command="echo 2",
        group_path=("packages", "cli", "unit"),
        status=JobStatus(state=JobState.PENDING),
    )

    by_group = jobs_mod.filter_jobs([j_core, j_cli], search_text="r-grp:packages/core")
    assert [j.id for j in by_group] == ["j-f-core"]

    events: dict[str, Any] = {}
    dialog_btns: dict[str, Any] = {}

    def _cap_btn(label: str = "", *_a: object, **kwargs: Any) -> Any:
        if "on_click" in kwargs:
            dialog_btns[label] = kwargs["on_click"]
        return fake_el()

    fake_ui = SimpleNamespace(
        label=lambda *_a, **_k: fake_el(),
        table=lambda *_a, **_k: _FakeTable(events),
        dialog=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        switch=lambda *_a, **_k: fake_el(),
        timer=lambda *_a, **_k: fake_el(),
        button=_cap_btn,
        html=lambda *_a, **_k: fake_el(),
        notify=lambda *_a, **_k: None,
        navigate=SimpleNamespace(reload=lambda: None, to=lambda *_a, **_k: None),
    )
    monkeypatch.setattr(jobs_mod, "ui", fake_ui)
    monkeypatch.setattr(drawer_mod, "ui", fake_ui)
    monkeypatch.setattr(_dr_actions, "ui", fake_ui)
    monkeypatch.setattr(_dr_job, "ui", fake_ui)
    monkeypatch.setattr(_dr_run, "ui", fake_ui)
    monkeypatch.setattr(_dr_stats, "ui", fake_ui)
    monkeypatch.setattr(_dr_timeline, "ui", fake_ui)
    monkeypatch.setattr(logs_mod, "ui", fake_ui)

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="r-grp", name="grp"),
            jobs=[j_core, j_cli],
            dependencies={"j-f-cli": ["j-f-core"]},
        )
    )
    runs_list = await controller.list_runs()
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))

    await jobs_mod.render_jobs_section(
        pipeline, ident, jobs=[j_core, j_cli], runs=runs_list
    )
    await events["cancel_job"](SimpleNamespace(args={"job_id": "j-f-core"}))
    assert "Confirm Cancel Job" in dialog_btns
    await dialog_btns["Confirm Cancel Job"]()

    cli_after = await controller.get_job("j-f-cli")
    assert cli_after.outcome == TerminalOutcome.CANCELLED


def test_format_job_timeout_and_sort_by_timeout() -> None:
    """Verify timeout formatting, UTC deadline tooltip, and timeout column sorting."""
    from datetime import UTC, datetime, timedelta

    now = datetime(2026, 12, 3, 0, 0, 0, tzinfo=UTC)
    j_imminent = JobSpec(
        id="j-imminent",
        run_id="r-t",
        name="imminent",
        command="echo 1",
        timeout_seconds=60,
        deadline_at=now + timedelta(seconds=10),
        status=JobStatus(state=JobState.RUNNING),
    )
    j_short = JobSpec(
        id="j-short",
        run_id="r-t",
        name="short",
        command="echo 2",
        timeout_seconds=120,
        deadline_at=now + timedelta(seconds=45),
        status=JobStatus(state=JobState.RUNNING),
    )
    j_long = JobSpec(
        id="j-long",
        run_id="r-t",
        name="long",
        command="echo 3",
        timeout_seconds=900,
        deadline_at=now + timedelta(minutes=12, seconds=30),
        status=JobStatus(state=JobState.RUNNING),
    )
    j_none = JobSpec(
        id="j-none",
        run_id="r-t",
        name="none",
        command="echo 4",
        status=JobStatus(state=JobState.RUNNING),
    )

    lbl_imm, tip_imm, _, urg_imm = jobs_mod.format_job_timeout(j_imminent, now=now)
    assert lbl_imm == "Imminent"
    assert "2026-12-03 00:00:10 UTC" in tip_imm
    assert urg_imm is True

    lbl_short, _, _, urg_short = jobs_mod.format_job_timeout(j_short, now=now)
    assert lbl_short == "<1m"
    assert urg_short is True

    lbl_long, _, _, urg_long = jobs_mod.format_job_timeout(j_long, now=now)
    assert lbl_long == "12m 30s"
    assert urg_long is False

    lbl_none, tip_none, _, urg_none = jobs_mod.format_job_timeout(j_none, now=now)
    assert lbl_none == "—"
    assert tip_none == "No timeout configured"
    assert urg_none is False

    rows = jobs_mod.build_job_rows([j_none, j_long, j_imminent])
    sorted_rows = jobs_mod.sort_job_rows(rows, "timeout", descending=False)
    assert [r["job_id"] for r in sorted_rows] == ["j-imminent", "j-long", "j-none"]


@pytest.mark.asyncio
async def test_jobs_table_load_more_jobs_callback(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
    fake_table: Any,
) -> None:
    """Verify Load More Jobs button increments history_limit and invokes on_refresh."""
    from types import SimpleNamespace

    from hexastack_auth.domain.models import Identity

    from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
    from hexaqueue_dashboard.adapters.ui.state import JobsTableUIState
    from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
    from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline

    buttons: dict[str, Any] = {}

    def _cap_button(label: str = "", *_a: object, **kwargs: Any) -> Any:
        if "on_click" in kwargs:
            buttons[label] = kwargs["on_click"]
        return fake_el()

    fake_ui = SimpleNamespace(
        label=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        select=lambda *_a, **_k: fake_el(),
        input=lambda *_a, **_k: fake_el(),
        table=fake_table,
        button=_cap_button,
    )
    monkeypatch.setattr(jobs_mod, "ui", fake_ui)

    ctrl = LocalSchedulerControllerAdapter(queue=InMemoryJobQueueAdapter())
    jobs = [
        JobSpec(id=f"j-{i}", run_id="r-1", name=f"job-{i}", command="echo ok")
        for i in range(3)
    ]
    pipeline = create_hexaqueue_execution_pipeline(controller=ctrl)
    ident = Identity(user_id="alice", roles=frozenset({"admin"}))
    state = JobsTableUIState(history_limit=1)
    refreshed: list[bool] = []
    await jobs_mod.render_jobs_section(
        pipeline,
        ident,
        jobs=jobs,
        runs=[],
        table_state=state,
        on_refresh=lambda: refreshed.append(True),
    )
    load_btn = [cb for lbl, cb in buttons.items() if "Load More Jobs" in lbl]
    assert len(load_btn) == 1
    load_btn[0]()
    assert state.history_limit == 51
    assert refreshed == [True]


def test_filter_jobs_and_kpis_by_owner() -> None:
    """Verify owner_filter narrows both job list and KPI summary counts."""
    j_alice = JobSpec(
        id="j-a", run_id="r-1", owner="alice", name="build", command="true"
    )
    j_bob = JobSpec(id="j-b", run_id="r-2", owner="bob", name="test", command="true")

    only_alice = jobs_mod.filter_jobs([j_alice, j_bob], owner_filter="alice")
    assert [j.id for j in only_alice] == ["j-a"]

    all_jobs = jobs_mod.filter_jobs([j_alice, j_bob], owner_filter="ALL")
    assert len(all_jobs) == 2

    total, _running, _pending, is_filtered = jobs_mod.compute_filtered_kpi_counts(
        [j_alice, j_bob], owner_filter="bob"
    )
    assert total == 1
    assert is_filtered is True
