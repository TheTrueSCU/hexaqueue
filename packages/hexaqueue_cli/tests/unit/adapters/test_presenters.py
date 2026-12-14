"""Unit tests for modular @presenter adapters and PresenterRegistry dispatch."""

from __future__ import annotations

from datetime import UTC, datetime
from io import StringIO

import pytest
from hexastack_core.domain import Generic
from hexastack_cqrs.adapters.buses.command.synchronous import SynchronousCommandBus
from hexastack_cqrs.adapters.buses.event.synchronous import SynchronousEventBus
from hexastack_cqrs.adapters.buses.query.synchronous import SynchronousQueryBus
from hexastack_cqrs.infra.autodiscovery import autodiscover_cqrs
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_cqrs.infra.registries.command import CommandRegistry
from hexastack_cqrs.infra.registries.handler import HandlerRegistry
from hexastack_cqrs.infra.registries.presenter import PresenterRegistryError
from hexastack_cqrs.infra.registries.query import QueryRegistry
from rich.console import Console

from hexaqueue_cli.adapters.presenters import (
    SUPPORTED_FORMATS,
    create_hexaqueue_presenter_registry,
    present_dto,
)
from hexaqueue_cli.domain.models import (
    BastionSessionListReport,
    ClusterStatsReport,
    ClusterTopReport,
    CollateralListReport,
    JobListReport,
    NodesListReport,
    RunListReport,
    WorkflowStateReport,
)
from hexaqueue_core.domain.cqrs import GetQueueStatsQuery
from hexaqueue_core.domain.explainability import (
    FairShareNodeReport,
    FairShareTreeReport,
    PriorityBreakdown,
    SchedulingDecisionReport,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState, RunState
from hexaqueue_server.domain.models import RunStatusReport


def _make_console() -> tuple[Console, StringIO]:
    buf = StringIO()
    return Console(file=buf, force_terminal=False, width=120), buf


def test_presenter_registry_registers_all_dtos_and_formats() -> None:
    """Verify create_hexaqueue_presenter_registry populates all DTO/format pairs."""
    console, _ = _make_console()
    registry = create_hexaqueue_presenter_registry(console=console)
    expected_dtos: tuple[type[Generic], ...] = (
        RunStatusReport,
        RunListReport,
        JobSpec,
        JobListReport,
        CollateralListReport,
        ClusterStatsReport,
        NodesListReport,
        FairShareTreeReport,
        SchedulingDecisionReport,
        BastionSessionListReport,
        ClusterTopReport,
        WorkflowStateReport,
    )
    for dto_cls in expected_dtos:
        for fmt in SUPPORTED_FORMATS:
            assert (dto_cls, fmt) in registry
    assert (SchedulingDecisionReport, "why") in registry


def test_autodiscover_cqrs_discovers_hexaqueue_presenters() -> None:
    """Verify autodiscover_cqrs registers @presenter classes onto ExecutionPipeline."""
    handler_reg = HandlerRegistry()
    query_reg = QueryRegistry()
    query_reg.register(GetQueueStatsQuery)
    stats = ClusterStatsReport(
        active_workers=2,
        total_jobs=5,
        pending_jobs=1,
        running_jobs=2,
        completed_jobs=2,
    )
    handler_reg.register(GetQueueStatsQuery, lambda _qry: stats)

    pipeline = ExecutionPipeline(
        command_bus=SynchronousCommandBus(handler_registry=handler_reg),
        query_bus=SynchronousQueryBus(handler_registry=handler_reg),
        event_bus=SynchronousEventBus(),
        command_registry=CommandRegistry(),
        query_registry=query_reg,
        handler_registry=handler_reg,
    )
    autodiscover_cqrs(["hexaqueue_cli.adapters.presenters"], pipeline)

    assert pipeline._presenter_registry.get(ClusterStatsReport, "json") is not None
    result = pipeline.execute(GetQueueStatsQuery(), output_format="json")
    assert result == stats


def test_present_dto_renders_collection_and_single_dtos() -> None:
    """Verify present_dto dispatches single and collection Generic DTOs cleanly."""
    console, buf = _make_console()
    run_report = RunStatusReport(
        run_id="run-1",
        state=RunState.RUNNING,
        total_jobs=2,
        completed_jobs=1,
        failed_jobs=0,
        pending_jobs=0,
        running_jobs=1,
        created_at=datetime.now(UTC),
    )
    present_dto(RunListReport(runs=[run_report]), "json", console=console)
    assert "run-1" in buf.getvalue()

    buf.seek(0)
    buf.truncate(0)
    job = JobSpec(id="job-1", run_id="run-1", name="test-job", command="echo ok")
    present_dto(JobListReport(jobs=[job]), "json", console=console)
    assert "job-1" in buf.getvalue()

    buf.seek(0)
    buf.truncate(0)
    explain = SchedulingDecisionReport(
        job_id="job-1",
        user="rjdw",
        state=JobState.PENDING,
        queue_position=1,
        queue_total=1,
        priority_breakdown=PriorityBreakdown(
            base_score=50.0,
            age_score=10.0,
            fairshare_score=40.0,
            preemption_bonus=0.0,
            total_priority=100.0,
            age_seconds=60.0,
            fairshare_factor=0.9,
            target_share=0.5,
            actual_usage=0.1,
        ),
        summary="Waiting for slots",
    )
    present_dto(explain, "why", console=console)
    assert "Waiting for slots" in buf.getvalue()

    buf.seek(0)
    buf.truncate(0)
    fs = FairShareTreeReport(
        root=FairShareNodeReport(
            id="root",
            shares=1.0,
            target_share=1.0,
            raw_usage=0.0,
            decayed_usage=0.0,
            fairshare_factor=1.0,
        ),
        half_life_seconds=3600.0,
        total_decayed_usage=0.0,
    )
    present_dto(fs, "json", console=console)
    assert "root" in buf.getvalue()


def test_present_dto_raises_for_unregistered_format() -> None:
    """Verify PresenterRegistryError is raised for unknown output formats."""
    console, _ = _make_console()
    stats = ClusterStatsReport(active_workers=1)
    with pytest.raises(PresenterRegistryError):
        present_dto(stats, "xml", console=console)
