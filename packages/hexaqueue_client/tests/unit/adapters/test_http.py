"""Unit tests for hexaqueue_client.adapters.http."""

from __future__ import annotations

import json

import httpx
import pytest

from hexaqueue_client.adapters.http import HttpHexaqueueClient
from hexaqueue_client.domain.models import (
    ClientConfig,
    ClientConnectionError,
    ClientResponseError,
    JobSubmitRequest,
    RunSubmitRequest,
)
from hexaqueue_core.adapters.codec import CodecRegistry


def _mock_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/v1/jobs" and request.method == "POST":
        return httpx.Response(200, json={"job_id": "remote-123"})
    if request.url.path == "/v1/jobs/remote-123" and request.method == "GET":
        return httpx.Response(
            200,
            json={"job_id": "remote-123", "state": "COMPLETED", "result": {"ok": True}},
        )
    if request.url.path == "/v1/jobs/remote-123/cancel" and request.method == "POST":
        return httpx.Response(200, json={"cancelled": True})
    if request.url.path == "/v1/runs" and request.method == "POST":
        return httpx.Response(200, json={"run_id": "run-99"})
    if request.url.path == "/v1/runs/run-99" and request.method == "GET":
        return httpx.Response(
            200, json={"run_id": "run-99", "state": "RUNNING", "outcome": None}
        )
    if request.url.path == "/v1/teams" and request.method == "GET":
        return httpx.Response(200, json={"teams": [{"id": "core"}]})
    if request.url.path == "/v1/jobs/error":
        return httpx.Response(500, text="boom")
    return httpx.Response(404, text="not found")


def test_http_client_jobs_runs_teams_and_errors() -> None:
    """HttpHexaqueueClient handles jobs, runs, teams, and error responses."""
    httpx_client = httpx.Client(transport=httpx.MockTransport(_mock_handler))
    with HttpHexaqueueClient(
        ClientConfig(base_url="http://hq.local:8000", api_token="tok"),
        client=httpx_client,
    ) as client:
        job_id = client.submit_job(
            JobSubmitRequest(task_id="t-1", callable_name="mod.fn")
        )
        assert job_id == "remote-123"

        status = client.get_job(job_id)
        assert status.state == "COMPLETED"
        assert status.result == {"ok": True}
        assert client.cancel_job(job_id) is True

        run_id = client.submit_run(RunSubmitRequest(run_id="r-1", name="nightly"))
        assert run_id == "run-99"
        assert client.get_run(run_id).state == "RUNNING"
        assert client.list_teams() == [{"id": "core"}]

        with pytest.raises(ClientResponseError) as exc_info:
            client.get_job("error")
        assert exc_info.value.status_code == 500
    httpx_client.close()


def test_http_client_msgpack_and_connection_error() -> None:
    """HttpHexaqueueClient speaks negotiated MessagePack and wraps httpx errors."""
    registry = CodecRegistry(compression_threshold_bytes=0)

    def _msgpack_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept"].startswith("application/msgpack")
        encoded = registry.encode_for_accept(
            {"job_id": "mp-1"}, accept="application/msgpack"
        )
        return httpx.Response(200, content=encoded.data, headers=encoded.headers())

    httpx_client = httpx.Client(transport=httpx.MockTransport(_msgpack_handler))
    client = HttpHexaqueueClient(
        ClientConfig(base_url="http://hq.local:8000", prefer_msgpack=True),
        client=httpx_client,
        registry=registry,
    )
    assert (
        client.submit_job(JobSubmitRequest(task_id="t-mp", callable_name="fn"))
        == "mp-1"
    )
    httpx_client.close()

    def _fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    err_httpx = httpx.Client(transport=httpx.MockTransport(_fail))
    err_client = HttpHexaqueueClient(client=err_httpx)
    with pytest.raises(ClientConnectionError, match="refused"):
        err_client.get_job("x")
    err_httpx.close()
    assert json.loads(b'{"a": 1}') == {"a": 1}


def test_http_client_cqrs_and_team_crud() -> None:
    """HttpHexaqueueClient dispatches CQRS queries/commands and team CRUD endpoints."""
    from hexaqueue_core.domain.cqrs import (
        CancelJobCommand,
        CancelRunCommand,
        GetJobQuery,
        GetRunStatusQuery,
        ListJobsQuery,
        ListRunsQuery,
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/jobs/remote-123" and request.method == "GET":
            return httpx.Response(
                200, json={"job_id": "remote-123", "state": "COMPLETED"}
            )
        if path == "/v1/jobs/remote-123/cancel" and request.method == "POST":
            return httpx.Response(200, json={"cancelled": True})
        if path == "/v1/jobs" and request.method == "GET":
            return httpx.Response(200, json=[{"job_id": "remote-123"}])
        if path == "/v1/runs/run-99" and request.method == "GET":
            return httpx.Response(200, json={"run_id": "run-99", "state": "RUNNING"})
        if path == "/v1/runs/run-99/cancel" and request.method == "POST":
            return httpx.Response(200, json={"cancelled": True})
        if path == "/v1/runs" and request.method == "GET":
            return httpx.Response(200, json=[{"run_id": "run-99"}])
        if path == "/v1/teams" and request.method == "POST":
            return httpx.Response(201, json={"team_id": "ml"})
        if path == "/v1/teams/ml" and request.method == "GET":
            return httpx.Response(200, json={"team": {"team_id": "ml"}, "members": []})
        if path == "/v1/teams/ml/members/alice" and request.method == "PUT":
            return httpx.Response(200, json={"role": "lead"})
        if path == "/v1/teams/ml/members/alice" and request.method == "DELETE":
            return httpx.Response(200, json={"removed": True})
        if path == "/v1/teams/ml" and request.method == "DELETE":
            return httpx.Response(200, json={"deleted": True})
        return httpx.Response(404, text=path)

    from typing import Any

    httpx_client = httpx.Client(transport=httpx.MockTransport(_handler))
    client = HttpHexaqueueClient(
        ClientConfig(base_url="http://hq.local:8000", user_id="admin", elevate=True),
        client=httpx_client,
    )
    job_res: Any = client.execute_query(GetJobQuery(job_id="remote-123"))
    run_res: Any = client.execute_query(GetRunStatusQuery(run_id="run-99"))
    assert job_res.state == "COMPLETED"
    assert run_res.state == "RUNNING"
    assert client.execute_query(ListJobsQuery(run_id="run-99")) == [
        {"job_id": "remote-123"}
    ]
    assert client.execute_query(ListRunsQuery()) == [{"run_id": "run-99"}]
    assert client.execute_command(CancelJobCommand(job_id="remote-123")) is True
    assert client.execute_command(CancelRunCommand(run_id="run-99")) == {
        "cancelled": True
    }

    with pytest.raises(TypeError, match="Unsupported CQRS query"):
        client.execute_query(object())
    with pytest.raises(TypeError, match="Unsupported CQRS command"):
        client.execute_command(object())

    assert client.create_team("ml", name="ML")["team_id"] == "ml"
    assert client.get_team("ml")["team"] == {"team_id": "ml"}
    assert client.set_team_member("ml", "alice", role="lead")["role"] == "lead"
    assert client.remove_team_member("ml", "alice")["removed"] is True
    assert client.delete_team("ml")["deleted"] is True
    httpx_client.close()


def test_http_client_auth_endpoints() -> None:
    """HttpHexaqueueClient supports login, auth_me, and rotate_password."""

    def _auth_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/auth/login" and request.method == "POST":
            return httpx.Response(200, json={"token": "jwt-123", "user_id": "alice"})
        if path == "/auth/me" and request.method == "GET":
            return httpx.Response(200, json={"user_id": "alice", "roles": ["admin"]})
        if path == "/dashboard/auth/rotate-password" and request.method == "POST":
            return httpx.Response(200, json={"rotated": True})
        return httpx.Response(404, text=path)

    httpx_client = httpx.Client(transport=httpx.MockTransport(_auth_handler))
    client = HttpHexaqueueClient(
        ClientConfig(base_url="http://hq.local:8000", api_token="jwt-123"),
        client=httpx_client,
    )
    login_res = client.login("alice", "pw", device_label="laptop", os_name="linux")
    assert login_res["token"] == "jwt-123"
    assert client.auth_me()["user_id"] == "alice"
    assert client.rotate_password("alice", "old", "new")["rotated"] is True
    httpx_client.close()
