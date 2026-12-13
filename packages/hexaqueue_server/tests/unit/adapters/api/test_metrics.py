"""Unit tests for `/v1/metrics/flow` REST endpoint and RBAC scoping."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState, JobStatus, TerminalOutcome
from hexaqueue_server.adapters.api.metrics import create_metrics_router
from hexaqueue_server.ports.controller import SchedulerControllerPort


class _FakeController:
    def __init__(self, jobs: list[JobSpec]) -> None:
        self._jobs = jobs

    async def list_jobs(self) -> list[JobSpec]:
        return list(self._jobs)


class _FakeContainer:
    def __init__(self, mapping: dict[Any, Any]) -> None:
        self._mapping = mapping

    def __contains__(self, key: Any) -> bool:
        return key in self._mapping

    def resolve(self, key: Any) -> Any:
        return self._mapping[key]


def _make_job(job_id: str, user: str, worker_id: str) -> JobSpec:
    now = datetime.now(UTC)
    return JobSpec(
        id=job_id,
        run_id="run-1",
        name=job_id,
        command="echo hi",
        user=user,
        owner=user,
        assigned_worker_id=worker_id,
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
        created_at=now - timedelta(minutes=10),
        running_at=now - timedelta(minutes=8),
        completed_at=now - timedelta(minutes=5),
        updated_at=now - timedelta(minutes=5),
    )


def _build_app(jobs: list[JobSpec] | None) -> FastAPI:
    app = FastAPI()
    if jobs is not None:
        app.state.container = _FakeContainer(
            {SchedulerControllerPort: _FakeController(jobs)}
        )
    app.include_router(create_metrics_router(), prefix="/v1")
    return app


def test_flow_metrics_user_scope_filters_jobs_and_hides_workers() -> None:
    """Verify non-elevated callers only see their own jobs and no worker lifetimes."""
    app = _build_app(
        [
            _make_job("j-alice", "alice", "w-1"),
            _make_job("j-bob", "bob", "w-2"),
        ]
    )
    client = TestClient(app)
    res = client.get("/v1/metrics/flow?window=1h&user=alice")
    assert res.status_code == 200
    body = res.json()
    assert body["scope"] == "user"
    assert body["window"] == "1h"
    assert body["terminal"]["total"] == 1
    assert body["pending_latency"]["count"] == 1
    assert body["workers"] == []


def test_flow_metrics_elevated_scope_returns_cluster_and_workers(
    monkeypatch: Any,
) -> None:
    """Verify elevated operators see cluster-wide metrics and worker lifetimes."""
    monkeypatch.setenv("HEXAQUEUE_ADMIN_TOKEN", "secret-token")
    app = _build_app(
        [
            _make_job("j-alice", "alice", "w-1"),
            _make_job("j-bob", "bob", "w-2"),
        ]
    )
    client = TestClient(app)
    res = client.get(
        "/v1/metrics/flow?window=24h",
        headers={
            "X-Hexaqueue-User": "ops",
            "X-Hexaqueue-Elevate": "true",
            "X-Hexaqueue-Admin-Token": "secret-token",
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["scope"] == "cluster"
    assert body["terminal"]["total"] == 2
    assert len(body["workers"]) == 2
    assert [w["worker_id"] for w in body["workers"]] == ["w-1", "w-2"]


def test_flow_metrics_invalid_window_and_missing_controller() -> None:
    """Verify 422 on invalid window and 503 when controller is absent."""
    client_ok = TestClient(_build_app([]))
    res_bad = client_ok.get("/v1/metrics/flow?window=5m")
    assert res_bad.status_code == 422

    client_missing = TestClient(_build_app(None))
    res_503 = client_missing.get("/v1/metrics/flow?window=1h")
    assert res_503.status_code == 503
