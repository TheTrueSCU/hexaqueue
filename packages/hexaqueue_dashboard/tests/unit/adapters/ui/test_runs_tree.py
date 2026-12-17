"""Unit tests for expandable Runs & nested DAG tree view."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from hexastack_auth.domain.models import Identity

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState, JobStatus, RunState
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_dashboard.adapters.ui import inspection_drawer as drawer_mod
from hexaqueue_dashboard.adapters.ui import logs_view as logs_mod
from hexaqueue_dashboard.adapters.ui import runs_tree as runs_mod
from hexaqueue_dashboard.adapters.ui.inspection_drawer import actions as _dr_actions
from hexaqueue_dashboard.adapters.ui.inspection_drawer import job_drawer as _dr_job
from hexaqueue_dashboard.adapters.ui.inspection_drawer import run_drawer as _dr_run
from hexaqueue_dashboard.adapters.ui.inspection_drawer import stats as _dr_stats
from hexaqueue_dashboard.adapters.ui.inspection_drawer import timeline as _dr_timeline
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.domain.models import RunStatusReport, RunSubmission
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline


@pytest.mark.asyncio
async def test_runs_tree_builder_and_selection(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify nested DAG tree construction and node selection drawer dispatch."""
    select_cbs: list[Any] = []

    def _cap_tree(*_a: object, **kwargs: Any) -> Any:
        if "on_select" in kwargs:
            select_cbs.append(kwargs["on_select"])
        return fake_el()

    fake_ui = SimpleNamespace(
        label=lambda *_a, **_k: fake_el(),
        tree=_cap_tree,
        dialog=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        button=lambda *_a, **_k: fake_el(),
        html=lambda *_a, **_k: fake_el(),
        notify=lambda *_a, **_k: None,
        navigate=SimpleNamespace(reload=lambda: None, to=lambda *_a, **_k: None),
        switch=lambda *_a, **_k: fake_el(),
        timer=lambda *_a, **_k: fake_el(),
    )
    monkeypatch.setattr(runs_mod, "ui", fake_ui)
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
    await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="r-dag", name="nested-dag"),
            jobs=[root_job, child_job],
            dependencies={"j-child": ["j-root"]},
        )
    )
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))

    runs_list = await controller.list_runs()
    dag_jobs = await controller.list_jobs()
    nodes = runs_mod.build_run_tree_nodes(runs_list, dag_jobs)
    assert len(nodes) == 1
    children = nodes[0]["children"]
    assert isinstance(children, list)
    assert children[0]["job_id"] == "j-root"
    assert children[0]["children"][0]["job_id"] == "j-child"

    expanded: set[str] = {"run:r-dag"}
    runs_mod.render_runs_section(
        pipeline, ident, runs_list, dag_jobs, expanded_nodes=expanded
    )
    await select_cbs[0](SimpleNamespace(value="run:r-dag"))
    await select_cbs[0](SimpleNamespace(value="job:j-root"))


def test_render_runs_section_orders_newest_to_oldest(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify render_runs_section displays runs newest-to-oldest regardless of input order."""
    captured_nodes: list[list[dict[str, Any]]] = []

    def _cap_tree(nodes: list[dict[str, Any]], **_k: Any) -> Any:
        captured_nodes.append(nodes)
        return fake_el()

    fake_ui = SimpleNamespace(
        label=lambda *_a, **_k: fake_el(),
        tree=_cap_tree,
        button=lambda *_a, **_k: fake_el(),
    )
    monkeypatch.setattr(runs_mod, "ui", fake_ui)

    t0 = datetime(2026, 11, 18, 10, 0, tzinfo=UTC)
    r_old = RunStatusReport(
        run_id="r-old",
        state=RunState.DONE,
        total_jobs=1,
        completed_jobs=1,
        failed_jobs=0,
        running_jobs=0,
        pending_jobs=0,
        created_at=t0,
    )
    r_mid = RunStatusReport(
        run_id="r-mid",
        state=RunState.DONE,
        total_jobs=1,
        completed_jobs=1,
        failed_jobs=0,
        running_jobs=0,
        pending_jobs=0,
        created_at=t0 + timedelta(minutes=5),
    )
    r_new = RunStatusReport(
        run_id="r-new",
        state=RunState.RUNNING,
        total_jobs=1,
        completed_jobs=0,
        failed_jobs=0,
        running_jobs=1,
        pending_jobs=0,
        created_at=t0 + timedelta(minutes=10),
    )

    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))
    pipeline: Any = SimpleNamespace()
    runs_mod.render_runs_section(
        pipeline,
        ident,
        [r_old, r_new, r_mid],
        [],
        show_heading=False,
    )

    rendered_ids = [n["id"] for n in captured_nodes[0]]
    assert rendered_ids == ["run:r-new", "run:r-mid", "run:r-old"]


@pytest.mark.asyncio
async def test_runs_tree_hierarchical_groups_and_selection(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify group_path synthesizes nested group nodes without cross-group DAG hoisting."""
    select_cbs: list[Any] = []
    labels: list[str] = []

    def _cap_label(text: str = "", *_a: object, **_k: Any) -> Any:
        labels.append(str(text))
        return fake_el()

    def _cap_tree(*_a: object, **kwargs: Any) -> Any:
        if "on_select" in kwargs:
            select_cbs.append(kwargs["on_select"])
        return fake_el()

    fake_ui = SimpleNamespace(
        label=_cap_label,
        tree=_cap_tree,
        dialog=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        button=lambda *_a, **_k: fake_el(),
        html=lambda *_a, **_k: fake_el(),
        notify=lambda *_a, **_k: None,
        navigate=SimpleNamespace(reload=lambda: None, to=lambda *_a, **_k: None),
        switch=lambda *_a, **_k: fake_el(),
        timer=lambda *_a, **_k: fake_el(),
    )
    monkeypatch.setattr(runs_mod, "ui", fake_ui)
    monkeypatch.setattr(drawer_mod, "ui", fake_ui)
    monkeypatch.setattr(_dr_actions, "ui", fake_ui)
    monkeypatch.setattr(_dr_job, "ui", fake_ui)
    monkeypatch.setattr(_dr_run, "ui", fake_ui)
    monkeypatch.setattr(_dr_stats, "ui", fake_ui)
    monkeypatch.setattr(_dr_timeline, "ui", fake_ui)
    monkeypatch.setattr(logs_mod, "ui", fake_ui)

    core_parent = JobSpec(
        id="j-core-1",
        run_id="r-hier",
        name="core-parent",
        command="echo 1",
        group_path=("packages", "core"),
        status=JobStatus(state=JobState.RUNNING),
    )
    core_child = JobSpec(
        id="j-core-2",
        run_id="r-hier",
        name="core-child",
        command="echo 2",
        group_path=("packages", "core"),
        status=JobStatus(state=JobState.PENDING),
    )
    cli_job = JobSpec(
        id="j-cli-1",
        run_id="r-hier",
        name="cli-job",
        command="echo 3",
        group_path=("packages", "cli"),
        status=JobStatus(state=JobState.PENDING),
    )
    ungrouped_job = JobSpec(
        id="j-root-u",
        run_id="r-hier",
        name="ungrouped",
        command="echo 4",
        status=JobStatus(state=JobState.PENDING),
    )

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="r-hier", name="hierarchical-run"),
            jobs=[core_parent, core_child, cli_job, ungrouped_job],
            dependencies={"j-core-2": ["j-core-1"], "j-cli-1": ["j-core-1"]},
        )
    )
    await controller.mark_job_running("j-core-1", "w-1")
    runs_list = await controller.list_runs()
    all_jobs = await controller.list_jobs()

    # Search by group segment finds matching run
    matched = runs_mod.build_run_tree_nodes(runs_list, all_jobs, search_text="core")
    assert len(matched) == 1
    run_node = matched[0]
    run_children = run_node["children"]
    assert isinstance(run_children, list)
    assert [c["id"] for c in run_children] == [
        "group:r-hier:packages",
        "job:j-root-u",
    ]
    pkg_node = run_children[0]
    assert pkg_node["kind"] == "group"
    assert pkg_node["status"] == "RUNNING"
    pkg_children = pkg_node["children"]
    assert isinstance(pkg_children, list)
    assert [c["id"] for c in pkg_children] == [
        "group:r-hier:packages/core",
        "group:r-hier:packages/cli",
    ]
    # Intra-group DAG nests core_child under core_parent, while cli_job stays in packages/cli
    core_node = pkg_children[0]
    cli_node = pkg_children[1]
    assert [c["job_id"] for c in core_node["children"]] == ["j-core-1"]
    assert [c["job_id"] for c in core_node["children"][0]["children"]] == ["j-core-2"]
    assert [c["job_id"] for c in cli_node["children"]] == ["j-cli-1"]

    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))
    runs_mod.render_runs_section(pipeline, ident, runs_list, all_jobs)
    await select_cbs[0](SimpleNamespace(value="group:r-hier:packages/core"))
    has_group_header = any("Group: packages/core" in lbl for lbl in labels)
    assert has_group_header is True


@pytest.mark.asyncio
async def test_runs_tree_common_prefix_grouping_respects_explicit_group_path(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify common-prefix grouping nests ungrouped CI jobs without overriding explicit group_path."""
    labels: list[str] = []
    select_cbs: list[Any] = []

    def _cap_label(text: str = "", *_a: object, **_k: Any) -> Any:
        labels.append(str(text))
        return fake_el()

    def _cap_tree(*_a: object, **kwargs: Any) -> Any:
        if "on_select" in kwargs:
            select_cbs.append(kwargs["on_select"])
        return fake_el()

    fake_ui = SimpleNamespace(
        label=_cap_label,
        tree=_cap_tree,
        dialog=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        button=lambda *_a, **_k: fake_el(),
        html=lambda *_a, **_k: fake_el(),
        notify=lambda *_a, **_k: None,
        navigate=SimpleNamespace(reload=lambda: None, to=lambda *_a, **_k: None),
        switch=lambda *_a, **_k: fake_el(),
        timer=lambda *_a, **_k: fake_el(),
    )
    monkeypatch.setattr(runs_mod, "ui", fake_ui)
    monkeypatch.setattr(drawer_mod, "ui", fake_ui)
    monkeypatch.setattr(_dr_actions, "ui", fake_ui)
    monkeypatch.setattr(_dr_job, "ui", fake_ui)
    monkeypatch.setattr(_dr_run, "ui", fake_ui)
    monkeypatch.setattr(_dr_stats, "ui", fake_ui)
    monkeypatch.setattr(_dr_timeline, "ui", fake_ui)
    monkeypatch.setattr(logs_mod, "ui", fake_ui)

    explicit_job = JobSpec(
        id="j-exp-1",
        run_id="r-prefix",
        name="mutation-hexaqueue_server-custom",
        command="echo custom",
        group_path=("dsl-stage", "custom"),
        status=JobStatus(state=JobState.PENDING),
    )
    ungrouped_names = [
        "mutation-hexaqueue_server-batch-0-op0",
        "mutation-hexaqueue_server-batch-0-op1",
        "mutation-hexaqueue_server-batch-1",
        "mutation-hexaqueue_server-batch-2",
        "standalone-lint",
    ]
    ungrouped_jobs = [
        JobSpec(
            id=f"j-u-{i}",
            run_id="r-prefix",
            name=name,
            command="echo ok",
            status=JobStatus(state=JobState.PENDING),
        )
        for i, name in enumerate(ungrouped_names)
    ]

    all_jobs = [explicit_job, *ungrouped_jobs]
    run_report = RunStatusReport(
        run_id="r-prefix",
        name="CI Run [github-action-42]",
        state=RunState.RUNNING,
        total_jobs=len(all_jobs),
        completed_jobs=0,
        failed_jobs=0,
        pending_jobs=len(all_jobs),
        running_jobs=0,
        owner="ci",
        created_at=datetime(2026, 12, 4, 10, 0, tzinfo=UTC),
    )

    # 1. Explicit group_path stays top-level; ungrouped batch jobs nest by common prefix
    nodes = runs_mod.build_run_tree_nodes([run_report], all_jobs)
    children = nodes[0]["children"]
    assert isinstance(children, list)
    child_ids = [c["id"] for c in children]
    assert "group:r-prefix:dsl-stage" in child_ids
    assert "prefix:r-prefix:::mutation-hexaqueue_server-batch" in child_ids
    assert "job:j-u-4" in child_ids

    batch_node = next(
        c
        for c in children
        if c["id"] == "prefix:r-prefix:::mutation-hexaqueue_server-batch"
    )
    assert batch_node["total_jobs"] == 4
    batch_children = batch_node["children"]
    assert isinstance(batch_children, list)
    assert any(
        c["id"] == "prefix:r-prefix:::mutation-hexaqueue_server-batch-0"
        for c in batch_children
    )

    # 2. auto_group_prefixes=False disables prefix grouping completely
    flat_nodes = runs_mod.build_run_tree_nodes(
        [run_report], all_jobs, auto_group_prefixes=False
    )
    flat_children = flat_nodes[0]["children"]
    assert isinstance(flat_children, list)
    flat_ids = [c["id"] for c in flat_children]
    assert "group:r-prefix:dsl-stage" in flat_ids
    assert all(not str(cid).startswith("prefix:") for cid in flat_ids)

    # 3. Selecting auto-grouped prefix node opens group inspection drawer with matching jobs
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="r-prefix", name="CI Run [github-action-42]"),
            jobs=all_jobs,
        )
    )
    pipeline = create_hexaqueue_execution_pipeline(controller=controller)
    ident = Identity(user_id="rjdw", roles=frozenset({"admin"}))
    runs_mod.render_runs_section(pipeline, ident, [run_report], all_jobs)
    await select_cbs[0](
        SimpleNamespace(value="prefix:r-prefix:::mutation-hexaqueue_server-batch-0")
    )
    assert any("mutation-hexaqueue_server-batch-0" in lbl for lbl in labels)
