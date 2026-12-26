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
