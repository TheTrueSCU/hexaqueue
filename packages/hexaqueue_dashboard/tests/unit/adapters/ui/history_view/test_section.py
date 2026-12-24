"""Unit tests for History Explorer section rendering and drawer wiring."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import nicegui
import pytest
from hexastack_auth.domain.models import Identity

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState, JobStatus, TerminalOutcome
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_dashboard.adapters.ui import flow_metrics_view as _fm_view
from hexaqueue_dashboard.adapters.ui import history_timeline as _hist_tl
from hexaqueue_dashboard.adapters.ui import inspection_drawer as drawer_mod
from hexaqueue_dashboard.adapters.ui import logs_view as _logs_view
from hexaqueue_dashboard.adapters.ui.history_view import analytics as hist_analytics
from hexaqueue_dashboard.adapters.ui.history_view import section as hist_section
from hexaqueue_dashboard.adapters.ui.history_view import tables as hist_tables
from hexaqueue_dashboard.adapters.ui.inspection_drawer import actions as _dr_actions
from hexaqueue_dashboard.adapters.ui.inspection_drawer import job_drawer as _dr_job
from hexaqueue_dashboard.adapters.ui.inspection_drawer import run_drawer as _dr_run
from hexaqueue_dashboard.adapters.ui.inspection_drawer import stats as _dr_stats
from hexaqueue_dashboard.adapters.ui.inspection_drawer import timeline as _dr_timeline
from hexaqueue_dashboard.adapters.ui.state import DrawerUIState, HistoryUIState
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.domain.models import RunSubmission
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline


@pytest.mark.asyncio
async def test_history_explorer_pagination_and_drawers(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify history pagination, run/job filtering, and rowClick drawer opening."""
    events: dict[str, Any] = {}
    buttons: dict[str, Any] = {}

    class _HistTable:
        def classes(self, *_a: object) -> _HistTable:
            return self

        def add_slot(self, *_a: object, **_k: object) -> None:
            return None

        def on(self, name: str, cb: Any) -> None:
            events[name] = cb

    def _cap_btn(label: str = "", *_a: object, **kwargs: Any) -> Any:
        if "on_click" in kwargs:
            buttons[label] = kwargs["on_click"]
        return fake_el()

    fake_ui = SimpleNamespace(
        label=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        dialog=lambda *_a, **_k: fake_el(),
        button=_cap_btn,
        input=lambda *_a, **_k: fake_el(),
        select=lambda *_a, **_k: fake_el(),
        table=lambda *_a, **_k: _HistTable(),
        html=lambda *_a, **_k: fake_el(),
        notify=lambda *_a, **_k: None,
        navigate=SimpleNamespace(reload=lambda: None),
    )
    monkeypatch.setattr(nicegui, "ui", fake_ui)
    monkeypatch.setattr(_fm_view, "ui", fake_ui)
    monkeypatch.setattr(_hist_tl, "ui", fake_ui)
    monkeypatch.setattr(_logs_view, "ui", fake_ui)
    monkeypatch.setattr(hist_analytics, "ui", fake_ui)
    monkeypatch.setattr(hist_tables, "ui", fake_ui)
    monkeypatch.setattr(hist_section, "ui", fake_ui)
    monkeypatch.setattr(drawer_mod, "ui", fake_ui)
    monkeypatch.setattr(_dr_actions, "ui", fake_ui)
    monkeypatch.setattr(_dr_job, "ui", fake_ui)
    monkeypatch.setattr(_dr_run, "ui", fake_ui)
    monkeypatch.setattr(_dr_stats, "ui", fake_ui)
    monkeypatch.setattr(_dr_timeline, "ui", fake_ui)

    job = JobSpec(
        id="j-hist-1",
        run_id="r-hist-1",
        name="hist-job",
        command="echo ok",
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
    )
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    run_report = await controller.submit_run(
        RunSubmission(run_spec=RunSpec(id="r-hist-1", name="hist-run"), jobs=[job])
    )
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))

    refreshed = 0

    def _on_refresh() -> None:
        nonlocal refreshed
        refreshed += 1

    state = HistoryUIState()
    drawer_state = DrawerUIState(host=fake_el())
    hist_section.render_history_section(
        pipeline,
        ident,
        [run_report],
        [job],
        state,
        drawer_state,
        can_filter_owners=True,
        on_refresh=_on_refresh,
    )
    await events["rowClick"](SimpleNamespace(args=[None, {"job_id": "j-hist-1"}, 0]))
    buttons["Runs History"]()
    assert state.kind == "runs"
    assert refreshed == 1

    hist_section.render_history_section(
        pipeline,
        ident,
        [run_report],
        [job],
        state,
        drawer_state,
        can_filter_owners=False,
        on_refresh=_on_refresh,
    )
    await events["rowClick"](SimpleNamespace(args=[None, {"run_id": "r-hist-1"}, 0]))
