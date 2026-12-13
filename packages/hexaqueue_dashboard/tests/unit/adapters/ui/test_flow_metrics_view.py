"""Unit tests for the History Explorer Flow Metrics tab."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

from hexaqueue_core.domain.flow_metrics import (
    ActiveJobsPoint,
    FlowMetricsReport,
    FlowMetricsWindow,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState, JobStatus, TerminalOutcome
from hexaqueue_dashboard.adapters.ui import flow_metrics_view as mod
from hexaqueue_dashboard.adapters.ui.state import HistoryUIState


def _make_job(job_id: str, worker_id: str = "w-1") -> JobSpec:
    now = datetime.now(UTC)
    return JobSpec(
        id=job_id,
        run_id="run-1",
        name=job_id,
        command="echo ok",
        assigned_worker_id=worker_id,
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
        created_at=now - timedelta(minutes=10),
        running_at=now - timedelta(minutes=8),
        completed_at=now - timedelta(minutes=5),
        updated_at=now - timedelta(minutes=5),
    )


def test_build_active_jobs_svg_empty_and_populated() -> None:
    """Verify inline SVG renders accessible markup for empty and active series."""
    empty_report = FlowMetricsReport(window=FlowMetricsWindow.ONE_HOUR)
    empty_svg = mod.build_active_jobs_svg(empty_report)
    assert 'role="img"' in empty_svg
    assert "<title>Active jobs over time</title>" in empty_svg
    assert "No active jobs in selected window" in empty_svg

    now = datetime.now(UTC)
    populated_report = FlowMetricsReport(
        window=FlowMetricsWindow.TWENTY_FOUR_HOURS,
        active_series=[
            ActiveJobsPoint(bucket_start=now, running=2, pending=1, blocked=1),
            ActiveJobsPoint(bucket_start=now, provisioning=1, cleanup=1),
        ],
    )
    svg = mod.build_active_jobs_svg(populated_report)
    assert 'role="img"' in svg
    assert "<title>Active jobs over 24h</title>" in svg
    assert "Peak concurrent active jobs: 4." in svg
    assert "#10b981" in svg


def test_format_duration_and_resolve_window() -> None:
    """Verify compact duration labels and safe window fallback."""
    assert mod._format_duration(12.34) == "12.3s"
    assert mod._format_duration(150.0) == "2.5m"
    assert mod._format_duration(7200.0) == "2.0h"
    assert mod._resolve_window("7d") == FlowMetricsWindow.SEVEN_DAYS
    assert mod._resolve_window("invalid") == FlowMetricsWindow.TWENTY_FOUR_HOURS


def test_render_flow_metrics_tab_admin_vs_user(monkeypatch: Any) -> None:
    """Verify worker table renders only for admin view and window buttons wire callbacks."""
    ctx = MagicMock()
    ctx.__enter__.return_value = ctx
    ctx.__exit__.return_value = None

    labels: list[str] = []
    buttons: list[str] = []
    html_calls: list[str] = []
    table_calls: list[dict[str, Any]] = []
    kv_calls: list[list[tuple[str, str]]] = []

    class _FakeElement:
        def classes(self, *_a: Any, **_kw: Any) -> _FakeElement:
            return self

        def props(self, *_a: Any, **_kw: Any) -> _FakeElement:
            return self

        def __enter__(self) -> _FakeElement:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    fake_ui = MagicMock()
    fake_ui.row.return_value = _FakeElement()
    fake_ui.card.return_value = _FakeElement()

    def _label(text: str) -> _FakeElement:
        labels.append(text)
        return _FakeElement()

    def _button(text: str, **_kw: Any) -> _FakeElement:
        buttons.append(text)
        return _FakeElement()

    def _html(markup: str) -> _FakeElement:
        html_calls.append(markup)
        return _FakeElement()

    fake_ui.label.side_effect = _label
    fake_ui.button.side_effect = _button
    fake_ui.html.side_effect = _html

    monkeypatch.setattr(mod, "ui", fake_ui)
    monkeypatch.setattr(
        mod,
        "render_kv_strip",
        lambda items, **_kw: kv_calls.append(list(items)),
    )
    monkeypatch.setattr(
        mod,
        "create_responsive_table",
        lambda **kw: table_calls.append(kw),
    )

    state = HistoryUIState(kind="metrics", flow_window="1h")
    jobs = [_make_job("j-1", "w-alpha")]

    mod.render_flow_metrics_tab(
        jobs, history_state=state, is_admin_view=False, on_refresh=lambda: None
    )
    assert "1h" in buttons
    assert "24h" in buttons
    assert len(html_calls) == 1
    assert len(table_calls) == 0

    mod.render_flow_metrics_tab(
        jobs, history_state=state, is_admin_view=True, on_refresh=lambda: None
    )
    assert len(table_calls) == 1
    assert table_calls[0]["rows"][0]["worker_id"] == "w-alpha"
