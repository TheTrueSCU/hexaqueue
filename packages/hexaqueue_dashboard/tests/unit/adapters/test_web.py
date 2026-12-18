"""Unit tests for Hexaqueue Web Dashboard presentation router."""

import asyncio
from collections.abc import Generator
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState
from hexaqueue_core.domain.resources import ResourceRequirements
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_dashboard.adapters.web import _stream_dashboard_events_generator
from hexaqueue_dashboard.infra.app import create_dashboard_app
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.domain.models import RunSubmission
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline


@pytest.fixture
def hermetic_dashboard_client() -> Generator[TestClient]:
    """Hermetic fixture providing a clean Web Dashboard TestClient."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    seed_job = JobSpec(
        id="job-dash-1",
        run_id="run-dash-seed",
        name="task-dash",
        command="echo dash",
        resources=ResourceRequirements(cpus=1, ram_mb=1024),
        tags=["owner:alice"],
    )
    run_spec = RunSpec(id="run-dash-seed", name="seed-run", tags=["owner:alice"])
    asyncio.run(
        controller.submit_run(RunSubmission(run_spec=run_spec, jobs=[seed_job]))
    )
    log_store: dict[str, list[LogChunk]] = {
        "job-dash-1": [
            LogChunk(
                job_id="job-dash-1",
                stream="stdout",
                content="Dashboard worker initialized\n",
                offset=0,
            ),
        ]
    }
    pipeline = create_hexaqueue_execution_pipeline(
        controller=controller, log_store=log_store
    )
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    app = create_dashboard_app(pipeline=pipeline)
    with TestClient(app) as client:
        yield client
    monkeypatch.undo()


def test_dashboard_overview_and_telemetry(
    hermetic_dashboard_client: TestClient,
) -> None:
    """Verify cluster overview, stats, nodes, and fair-share hierarchy."""
    client = hermetic_dashboard_client

    # Overview
    overview_resp = client.get("/dashboard/overview")
    assert overview_resp.status_code == 200
    overview_data = overview_resp.json()
    assert "total_jobs" in overview_data
    assert "active_workers" in overview_data

    # Stats
    stats_resp = client.get("/dashboard/stats")
    assert stats_resp.status_code == 200
    assert "total_jobs" in stats_resp.json()

    # Nodes (empty list when no real workers are registered)
    nodes_resp = client.get("/dashboard/nodes")
    nodes_status = nodes_resp.status_code
    assert nodes_status == 200
    nodes_payload = nodes_resp.json()
    assert nodes_payload == []

    # Fair-share
    fs_resp = client.get("/dashboard/fairshare")
    assert fs_resp.status_code == 200
    assert fs_resp.json()["root"]["id"] == "root"


def test_dashboard_run_and_suite_submission(
    hermetic_dashboard_client: TestClient,
) -> None:
    """Verify run submission, suite submission, job listing, and detail views."""
    client = hermetic_dashboard_client

    # 1. Submit Run
    run_payload = {
        "run_spec": {"id": "run-dash-100", "name": "Dashboard Run"},
        "jobs": [
            {
                "id": "job-dash-2",
                "run_id": "run-dash-100",
                "name": "dash-task",
                "command": "echo hello",
                "resources": {"cpus": 1, "ram_mb": 512},
                "tags": ["owner:charlie"],
            }
        ],
        "dependencies": {},
        "user_id": "charlie",
        "elevate": False,
    }
    run_resp = client.post("/dashboard/runs/submit", json=run_payload)
    assert run_resp.status_code == 201
    assert run_resp.json()["run_id"] == "run-dash-100"

    # 2. Submit Suite
    suite_payload = {
        "suite_spec": {
            "id": "suite-dash-100",
            "name": "Suite Workload",
            "tasks": [
                {
                    "id": "task-suite-1",
                    "command": "echo suite",
                    "resources": {"cpus": 1, "ram_mb": 512},
                }
            ],
        },
        "user_id": "charlie",
        "elevate": False,
    }
    suite_resp = client.post("/dashboard/suites/submit", json=suite_payload)
    assert suite_resp.status_code == 201
    assert suite_resp.json()["run_id"] == "suite-dash-100"

    # Submit Run with user_id="default" and X-Hexaqueue-User header
    run_default_user_payload = {
        "run_spec": {"id": "run-dash-101", "name": "Default User Run"},
        "jobs": [
            {
                "id": "job-dash-3",
                "run_id": "run-dash-101",
                "name": "dash-task-3",
                "command": "echo default user",
                "resources": {"cpus": 1, "ram_mb": 512},
                "tags": ["owner:alice"],
            }
        ],
        "dependencies": {},
        "user_id": "default",
        "elevate": True,
    }
    run_resp2 = client.post(
        "/dashboard/runs/submit",
        json=run_default_user_payload,
        headers={"X-Hexaqueue-User": "alice"},
    )
    assert run_resp2.status_code == 201
    assert run_resp2.json()["run_id"] == "run-dash-101"

    # Submit Suite with user_id="default" and X-Hexaqueue-User header
    suite_default_payload = {
        "suite_spec": {
            "id": "suite-dash-101",
            "name": "Suite Workload Default",
            "tasks": [
                {
                    "id": "task-suite-2",
                    "command": "echo suite default",
                    "resources": {"cpus": 1, "ram_mb": 512},
                }
            ],
        },
        "user_id": "default",
        "elevate": True,
    }
    suite_resp2 = client.post(
        "/dashboard/suites/submit",
        json=suite_default_payload,
        headers={"X-Hexaqueue-User": "alice"},
    )
    assert suite_resp2.status_code == 201
    assert suite_resp2.json()["run_id"] == "suite-dash-101"

    # 3. List and Get Jobs (alice sees her own jobs; anonymous default sees none)
    anon_jobs_resp = client.get("/dashboard/jobs")
    assert anon_jobs_resp.status_code == 200
    assert anon_jobs_resp.json() == []

    jobs_resp = client.get("/dashboard/jobs", headers={"X-Hexaqueue-User": "alice"})
    assert jobs_resp.status_code == 200
    assert len(jobs_resp.json()) >= 1
    assert all(j["owner"] == "alice" for j in jobs_resp.json())

    single_job_resp = client.get(
        "/dashboard/jobs/job-dash-2", headers={"X-Hexaqueue-User": "charlie"}
    )
    assert single_job_resp.status_code == 200
    assert single_job_resp.json()["id"] == "job-dash-2"

    job3_resp = client.get(
        "/dashboard/jobs/job-dash-3", headers={"X-Hexaqueue-User": "alice"}
    )
    assert job3_resp.status_code == 200
    assert "owner:alice" in job3_resp.json()["tags"]


def test_dashboard_job_action_and_elevation(
    hermetic_dashboard_client: TestClient,
) -> None:
    """Verify least privilege and positive administrative elevation on job actions."""
    client = hermetic_dashboard_client

    # 1. Natural owner alice holds her job -> 200 OK
    alice_hold = client.post(
        "/dashboard/jobs/job-dash-1/action",
        headers={"X-Hexaqueue-User": "alice"},
        json={"action": "hold", "elevate": False},
    )
    assert alice_hold.status_code == 200
    assert alice_hold.json()["status"]["state"] == JobState.BLOCKED.value

    # 2. Cross-tenant user bob attempts to release alice's job without elevation -> 403 Forbidden
    bob_rel_forbidden = client.post(
        "/dashboard/jobs/job-dash-1/action",
        headers={"X-Hexaqueue-User": "bob"},
        json={"action": "release", "elevate": False},
    )
    assert bob_rel_forbidden.status_code == 403
    assert "Permission denied" in bob_rel_forbidden.json()["detail"]

    # 3. Cross-tenant user bob with positive elevation releases alice's job -> 200 OK
    bob_rel_elevated = client.post(
        "/dashboard/jobs/job-dash-1/action",
        headers={"X-Hexaqueue-User": "bob"},
        json={"action": "release", "elevate": True},
    )
    assert bob_rel_elevated.status_code == 200
    assert bob_rel_elevated.json()["status"]["state"] == JobState.PENDING.value

    # 4. Cancel action with elevation -> 200 OK
    admin_cancel = client.post(
        "/dashboard/jobs/job-dash-1/action",
        headers={"X-Hexaqueue-User": "bob", "X-Hexaqueue-Elevate": "true"},
        json={"action": "cancel", "elevate": False},
    )
    assert admin_cancel.status_code == 200
    assert admin_cancel.json()["status"]["state"] == JobState.DONE.value

    # 5. Invalid action -> 400 Bad Request
    invalid_resp = client.post(
        "/dashboard/jobs/job-dash-1/action",
        headers={"X-Hexaqueue-User": "alice"},
        json={"action": "reboot", "elevate": False},
    )
    assert invalid_resp.status_code == 400


def test_dashboard_explain_logs_terminal(
    hermetic_dashboard_client: TestClient,
) -> None:
    """Verify scheduling explainability, execution logs, and PTY terminal."""
    client = hermetic_dashboard_client

    # 1. Explain
    explain_resp = client.get(
        "/dashboard/jobs/job-dash-1/explain",
        headers={"X-Hexaqueue-User": "alice"},
    )
    assert explain_resp.status_code == 200
    assert explain_resp.json()["job_id"] == "job-dash-1"

    # 2. Logs
    logs_resp = client.get(
        "/dashboard/jobs/job-dash-1/logs",
        headers={"X-Hexaqueue-User": "alice"},
    )
    assert logs_resp.status_code == 200
    assert len(logs_resp.json()) == 1

    # 3. PTY Terminal
    term_resp = client.post(
        "/dashboard/jobs/job-dash-1/terminal",
        headers={"X-Hexaqueue-User": "alice"},
        json={
            "job_id": "job-dash-1",
            "session_id": "dash-term-1",
            "command": ["/bin/sh"],
        },
    )
    assert term_resp.status_code == 200
    assert term_resp.json()["session_id"] == "dash-term-1"

    term_default_session = client.post(
        "/dashboard/jobs/job-dash-1/terminal",
        headers={"X-Hexaqueue-User": "alice"},
        json={
            "job_id": "job-dash-1",
            "session_id": "dash-term-custom",
            "command": ["/bin/sh"],
            "user_id": "default",
        },
    )
    assert term_default_session.status_code == 200
    assert term_default_session.json()["session_id"] == "dash-term-custom"


def test_dashboard_collateral_and_bastion_elevation(
    hermetic_dashboard_client: TestClient,
) -> None:
    """Verify collateral upload and administrative bastion elevation."""
    client = hermetic_dashboard_client

    # 1. Collateral upload
    col_resp = client.post(
        "/dashboard/collateral/upload",
        headers={"X-Hexaqueue-User": "alice"},
        json={
            "name": "data.tar.gz",
            "size_bytes": 4096,
            "checksum_sha256": "f" * 64,
        },
    )
    assert col_resp.status_code == 200
    assert col_resp.json()["filename"] == "data.tar.gz"

    # 2. Bastion SSH without elevation -> 403 Forbidden
    bastion_forbidden = client.post(
        "/dashboard/nodes/worker-01/ssh",
        headers={"X-Hexaqueue-User": "alice"},
        json={"node_id": "worker-01", "elevate": False},
    )
    assert bastion_forbidden.status_code == 403
    assert "administrative elevation" in bastion_forbidden.json()["detail"]

    # 3. Bastion SSH with positive elevation -> 200 OK
    bastion_ok = client.post(
        "/dashboard/nodes/worker-01/ssh",
        headers={"X-Hexaqueue-User": "alice"},
        json={"node_id": "worker-01", "elevate": True},
    )
    assert bastion_ok.status_code == 200
    assert bastion_ok.json()["is_active"] is True
    assert bastion_ok.json()["session_id"].startswith("bastion-")

    # Bastion SSH with custom session_id
    bastion_custom = client.post(
        "/dashboard/nodes/worker-01/ssh",
        headers={"X-Hexaqueue-User": "alice"},
        json={
            "node_id": "worker-01",
            "session_id": "custom-bastion-42",
            "elevate": True,
        },
    )
    assert bastion_custom.status_code == 200
    assert bastion_custom.json()["session_id"] == "custom-bastion-42"

    # Bastion SSH with header elevation and payload elevate=False
    bastion_header_elevate = client.post(
        "/dashboard/nodes/worker-01/ssh",
        headers={"X-Hexaqueue-User": "alice", "X-Hexaqueue-Elevate": "true"},
        json={"node_id": "worker-01", "elevate": False},
    )
    assert bastion_header_elevate.status_code == 200

    # 4. Cancel run
    cancel_run_resp = client.post(
        "/dashboard/runs/run-dash-seed/cancel",
        headers={"X-Hexaqueue-User": "alice"},
    )
    assert cancel_run_resp.status_code == 200


def test_get_auth_context_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify get_auth_context resolution of user and elevation states."""
    from hexaqueue_dashboard.adapters.web import get_auth_context

    monkeypatch.delenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", raising=False)
    monkeypatch.delenv("HEXAQUEUE_ADMIN_TOKEN", raising=False)

    # 1. Defaults
    assert get_auth_context() == ("default", False)
    assert get_auth_context(None, None, False) == ("default", False)

    # 2. User identity
    assert get_auth_context(x_hexaqueue_user="alice") == ("alice", False)
    assert get_auth_context(x_hexaqueue_user="") == ("default", False)

    # 3. Elevation resolution (default fail-closed without token)
    with pytest.raises(HTTPException) as exc_info:
        get_auth_context(x_hexaqueue_elevate=True)
    assert exc_info.value.status_code == 403

    # Explicit anonymous elevation allowed
    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    assert get_auth_context(x_hexaqueue_elevate=True, elevate=False) == (
        "default",
        True,
    )
    assert get_auth_context(x_hexaqueue_elevate=False, elevate=True) == (
        "default",
        True,
    )
    assert get_auth_context(x_hexaqueue_elevate=True, elevate=True) == (
        "default",
        True,
    )
    assert get_auth_context(x_hexaqueue_user="charlie", x_hexaqueue_elevate=True) == (
        "charlie",
        True,
    )
    assert get_auth_context(x_hexaqueue_user="charlie", elevate=True) == (
        "charlie",
        True,
    )

    # Token-based elevation
    monkeypatch.setenv("HEXAQUEUE_ADMIN_TOKEN", "secret-test-token")
    with pytest.raises(HTTPException):
        get_auth_context(x_hexaqueue_elevate=True)
    assert get_auth_context(
        x_hexaqueue_elevate=True, x_hexaqueue_admin_token="secret-test-token"
    ) == ("default", True)
    assert get_auth_context(elevate=True, admin_token="secret-test-token") == (
        "default",
        True,
    )
    monkeypatch.undo()


def test_dashboard_command_elevation_and_user_mapping() -> None:
    """Verify endpoint dispatch mapping for user identity and elevation.

    Notes/Architectural Intent:
        Guarantees that user identity fallback to authenticated principal
        and elevation boolean composition (OR logic) behave correctly across
        run submissions, suite submissions, and PTY terminal activations.
    """
    from unittest.mock import MagicMock

    from fastapi.routing import APIRoute

    from hexaqueue_core.domain.cqrs import (
        CreatePtySessionCommand,
        SubmitRunCommand,
        SubmitSuiteCommand,
    )
    from hexaqueue_core.domain.job import JobSpec
    from hexaqueue_core.domain.resources import ResourceRequirements
    from hexaqueue_core.domain.run import RunSpec
    from hexaqueue_core.domain.suite import SuiteSpec, TaskSpec
    from hexaqueue_dashboard.adapters.web import create_dashboard_router

    router = create_dashboard_router()
    routes = {r.path: r.endpoint for r in router.routes if isinstance(r, APIRoute)}
    submit_run = routes["/dashboard/runs/submit"]
    submit_suite = routes["/dashboard/suites/submit"]
    create_terminal = routes["/dashboard/jobs/{job_id}/terminal"]

    mock_pip = MagicMock()
    job = JobSpec(
        id="j1",
        run_id="r1",
        name="j1",
        command="echo",
        resources=ResourceRequirements(cpus=1, ram_mb=512),
    )

    # 1. submit_run: user_id="default" falls back to auth user; user_id="bob" is preserved
    cmd_default = SubmitRunCommand(
        run_spec=RunSpec(id="r1", name="r1"),
        jobs=[job],
        user_id="default",
        elevate=False,
    )
    submit_run(cmd=cmd_default, pip=mock_pip, auth=("alice", False))
    dispatched = mock_pip.execute.call_args[0][0]
    assert dispatched.user_id == "alice"
    assert dispatched.elevate is False

    cmd_explicit = SubmitRunCommand(
        run_spec=RunSpec(id="r1", name="r1"),
        jobs=[job],
        user_id="bob",
        elevate=False,
    )
    submit_run(cmd=cmd_explicit, pip=mock_pip, auth=("alice", False))
    dispatched = mock_pip.execute.call_args[0][0]
    assert dispatched.user_id == "bob"
    assert dispatched.elevate is False

    # 2. submit_run: elevation OR composition
    cmd_elevated = SubmitRunCommand(
        run_spec=RunSpec(id="r1", name="r1"),
        jobs=[job],
        user_id="alice",
        elevate=True,
    )
    submit_run(cmd=cmd_elevated, pip=mock_pip, auth=("alice", False))
    dispatched = mock_pip.execute.call_args[0][0]
    assert dispatched.elevate is True

    submit_run(cmd=cmd_default, pip=mock_pip, auth=("alice", True))
    dispatched = mock_pip.execute.call_args[0][0]
    assert dispatched.elevate is True

    # 3. submit_suite: user_id fallback and elevation OR composition
    suite_cmd_default = SubmitSuiteCommand(
        suite_spec=SuiteSpec(
            id="s1",
            name="s1",
            tasks=[
                TaskSpec(
                    id="t1",
                    command="echo",
                    resources=ResourceRequirements(cpus=1, ram_mb=512),
                )
            ],
        ),
        user_id="default",
        elevate=False,
    )
    submit_suite(cmd=suite_cmd_default, pip=mock_pip, auth=("alice", False))
    dispatched = mock_pip.execute.call_args[0][0]
    assert dispatched.user_id == "alice"
    assert dispatched.elevate is False

    suite_cmd_explicit = SubmitSuiteCommand(
        suite_spec=SuiteSpec(
            id="s1",
            name="s1",
            tasks=[
                TaskSpec(
                    id="t1",
                    command="echo",
                    resources=ResourceRequirements(cpus=1, ram_mb=512),
                )
            ],
        ),
        user_id="bob",
        elevate=False,
    )
    submit_suite(cmd=suite_cmd_explicit, pip=mock_pip, auth=("alice", False))
    dispatched = mock_pip.execute.call_args[0][0]
    assert dispatched.user_id == "bob"
    assert dispatched.elevate is False

    suite_cmd_elevated = SubmitSuiteCommand(
        suite_spec=SuiteSpec(
            id="s1",
            name="s1",
            tasks=[
                TaskSpec(
                    id="t1",
                    command="echo",
                    resources=ResourceRequirements(cpus=1, ram_mb=512),
                )
            ],
        ),
        user_id="alice",
        elevate=True,
    )
    submit_suite(cmd=suite_cmd_elevated, pip=mock_pip, auth=("alice", False))
    dispatched = mock_pip.execute.call_args[0][0]
    assert dispatched.elevate is True

    submit_suite(cmd=suite_cmd_default, pip=mock_pip, auth=("alice", True))
    dispatched = mock_pip.execute.call_args[0][0]
    assert dispatched.elevate is True

    # 4. create_terminal: elevation OR composition
    pty_cmd = CreatePtySessionCommand(
        job_id="j1",
        session_id="pty-test",
        command=["/bin/sh"],
        user_id="default",
        elevate=False,
    )
    create_terminal(job_id="j1", cmd=pty_cmd, pip=mock_pip, auth=("alice", False))
    dispatched = mock_pip.execute.call_args[0][0]
    assert dispatched.elevate is False

    create_terminal(job_id="j1", cmd=pty_cmd, pip=mock_pip, auth=("alice", True))
    dispatched = mock_pip.execute.call_args[0][0]
    assert dispatched.elevate is True

    pty_cmd_elevated = CreatePtySessionCommand(
        job_id="j1",
        session_id="pty-test",
        command=["/bin/sh"],
        user_id="default",
        elevate=True,
    )
    create_terminal(
        job_id="j1", cmd=pty_cmd_elevated, pip=mock_pip, auth=("alice", False)
    )
    dispatched = mock_pip.execute.call_args[0][0]
    assert dispatched.elevate is True


def test_dashboard_health_endpoint(hermetic_dashboard_client: TestClient) -> None:
    """Verify lightweight `/dashboard/health` heartbeat returns live status."""
    resp = hermetic_dashboard_client.get("/dashboard/health")
    status_code = resp.status_code
    assert status_code == 200
    payload = resp.json()
    assert payload == {"status": "live"}


def test_dashboard_events_sse_requires_auth_and_streams_snapshot(
    hermetic_dashboard_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `/dashboard/events` enforces auth and streams an initial SSE snapshot."""
    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "0")
    unauth = hermetic_dashboard_client.get("/dashboard/events?once=true")
    unauth_code = unauth.status_code
    assert unauth_code == 401

    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    resp = hermetic_dashboard_client.get("/dashboard/events?once=true")
    ok_code = resp.status_code
    assert ok_code == 200
    content_type = resp.headers.get("content-type", "")
    assert "text/event-stream" in content_type
    body = resp.text
    assert "event: snapshot" in body
    assert "data:" in body


@pytest.mark.asyncio
async def test_dashboard_events_generator_emits_heartbeat_and_cluster_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify SSE generator emits snapshot, heartbeat on idle, and cluster_update on change."""
    snapshots: list[dict[str, Any]] = [
        {"timestamp": "t1", "stats": {"total_jobs": 1}, "nodes_count": 1, "jobs": []},
        {"timestamp": "t2", "stats": {"total_jobs": 1}, "nodes_count": 1, "jobs": []},
        {"timestamp": "t3", "stats": {"total_jobs": 2}, "nodes_count": 1, "jobs": []},
    ]
    idx = 0

    def _fake_snapshot(_pip: object, _uid: str, _elev: bool) -> dict[str, Any]:
        nonlocal idx
        val = snapshots[min(idx, len(snapshots) - 1)]
        idx += 1
        return val

    monkeypatch.setattr(
        "hexaqueue_dashboard.adapters.web._build_sse_snapshot",
        _fake_snapshot,
    )

    calls = 0

    async def _is_disconnected() -> bool:
        nonlocal calls
        calls += 1
        return calls > 3

    fake_req: Any = SimpleNamespace(is_disconnected=_is_disconnected)
    gen = _stream_dashboard_events_generator(
        fake_req,
        MagicMock(),
        "rjdw",
        True,
        0.1,
        False,
    )
    events = [chunk async for chunk in gen]
    event_count = len(events)
    assert event_count == 3
    assert "event: snapshot" in events[0]
    assert "event: heartbeat" in events[1]
    assert "event: cluster_update" in events[2]


def test_dashboard_list_runs_endpoint(
    hermetic_dashboard_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify GET /dashboard/runs returns seeded runs."""
    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    resp = hermetic_dashboard_client.get("/dashboard/runs?elevate=true")
    status_code = resp.status_code
    assert status_code == 200
    runs = resp.json()
    assert len(runs) >= 1
    assert runs[0]["run_id"] == "run-dash-seed"


def test_dashboard_cancel_group_and_cascade_job_endpoints(
    hermetic_dashboard_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify dashboard group cancel route, 422 validation, and cascade job cancel."""
    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    client = hermetic_dashboard_client

    sub1 = {
        "run_spec": {"id": "run-web-cas", "name": "web-cascade"},
        "jobs": [
            {
                "id": "j-web-1",
                "run_id": "run-web-cas",
                "name": "p",
                "command": "echo 1",
                "group_path": ["pkg", "core"],
            },
            {
                "id": "j-web-2",
                "run_id": "run-web-cas",
                "name": "c",
                "command": "echo 2",
                "group_path": ["pkg", "core"],
            },
            {
                "id": "j-web-3",
                "run_id": "run-web-cas",
                "name": "other",
                "command": "echo 3",
                "group_path": ["pkg", "cli"],
            },
        ],
        "dependencies": {"j-web-2": ["j-web-1"]},
    }
    sub1_resp = client.post("/dashboard/runs/submit?elevate=true", json=sub1)
    assert sub1_resp.status_code == 201

    cas_resp = client.post(
        "/dashboard/jobs/j-web-1/action?elevate=true",
        json={"action": "cancel", "cascade": True},
    )
    assert cas_resp.status_code == 200
    jobs_after_cas = {
        j["id"]: j
        for j in client.get("/dashboard/jobs?elevate=true").json()
        if j["run_id"] == "run-web-cas"
    }
    assert jobs_after_cas["j-web-1"]["status"]["outcome"] == "CANCELLED"
    assert jobs_after_cas["j-web-2"]["status"]["outcome"] == "CANCELLED"
    assert jobs_after_cas["j-web-3"]["status"]["outcome"] is None

    grp_resp = client.post(
        "/dashboard/runs/run-web-cas/groups/pkg/cli/cancel?elevate=true"
    )
    assert grp_resp.status_code == 200
    jobs_after_grp = {
        j["id"]: j
        for j in client.get("/dashboard/jobs?elevate=true").json()
        if j["run_id"] == "run-web-cas"
    }
    assert jobs_after_grp["j-web-3"]["status"]["outcome"] == "CANCELLED"

    bad_resp = client.post(
        "/dashboard/runs/run-web-cas/groups/pkg//cancel?elevate=true"
    )
    assert bad_resp.status_code == 422


def test_dashboard_rerun_job_and_run_endpoints(
    hermetic_dashboard_client: TestClient,
) -> None:
    """Verify POST /dashboard/jobs/{id}/action (rerun) and /dashboard/runs/{id}/rerun."""
    client = hermetic_dashboard_client
    sub = {
        "run_spec": {"id": "run-web-rerun", "name": "web-rerun"},
        "jobs": [
            {
                "id": "j-wr-1",
                "run_id": "run-web-rerun",
                "name": "j1",
                "command": "echo 1",
            },
            {
                "id": "j-wr-2",
                "run_id": "run-web-rerun",
                "name": "j2",
                "command": "echo 2",
            },
        ],
    }
    sub_resp = client.post("/dashboard/runs/submit?elevate=true", json=sub)
    assert sub_resp.status_code == 201

    cancel_resp = client.post(
        "/dashboard/jobs/j-wr-1/action?elevate=true",
        json={"action": "cancel"},
    )
    assert cancel_resp.status_code == 200

    rerun_job_resp = client.post(
        "/dashboard/jobs/j-wr-1/action?elevate=true",
        json={"action": "rerun"},
    )
    assert rerun_job_resp.status_code == 200
    assert rerun_job_resp.json()["retry_count"] == 1
    assert rerun_job_resp.json()["status"]["state"] == "PENDING"

    cancel2_resp = client.post(
        "/dashboard/jobs/j-wr-2/action?elevate=true",
        json={"action": "cancel"},
    )
    assert cancel2_resp.status_code == 200

    rerun_run_resp = client.post(
        "/dashboard/runs/run-web-rerun/rerun?failed_only=true&elevate=true"
    )
    assert rerun_run_resp.status_code == 200
    assert rerun_run_resp.json()["pending_jobs"] == 2
