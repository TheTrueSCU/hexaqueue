"""Unit tests for AsyncHttpHexaqueueClient."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from hexaqueue_client.adapters.async_http import AsyncHttpHexaqueueClient
from hexaqueue_client.domain.models import (
    ClientConfig,
    ClientConnectionError,
    ClientResponseError,
    JobStatusResponse,
    JobSubmitRequest,
    RunStatusResponse,
    RunSubmitRequest,
)
from hexaqueue_core.domain.cqrs import (
    CancelJobCommand,
    CancelRunCommand,
    GetJobQuery,
    GetRunStatusQuery,
    ListJobsQuery,
    ListRunsQuery,
)


def _mock_async_client(
    handler: Callable[[httpx.Request], httpx.Response],
) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_async_client_job_and_run_lifecycle() -> None:
    """Verify submit/get/cancel job and submit/get run over MockTransport."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/v1/jobs":
            return httpx.Response(200, json={"job_id": "job-async-1"})
        if request.method == "GET" and path == "/v1/jobs/job-async-1":
            return httpx.Response(
                200, json={"job_id": "job-async-1", "state": "succeeded"}
            )
        if request.method == "POST" and path == "/v1/jobs/job-async-1/cancel":
            return httpx.Response(200, json={"cancelled": True})
        if request.method == "POST" and path == "/v1/runs":
            return httpx.Response(200, json={"run_id": "run-async-1"})
        if request.method == "GET" and path == "/v1/runs/run-async-1":
            return httpx.Response(
                200,
                json={"run_id": "run-async-1", "state": "running", "outcome": None},
            )
        return httpx.Response(404, text=f"unexpected {request.method} {path}")

    async with (
        _mock_async_client(handler) as inner,
        AsyncHttpHexaqueueClient(
            ClientConfig(base_url="http://controller.local"),
            client=inner,
        ) as sdk,
    ):
        job_id = await sdk.submit_job(
            JobSubmitRequest(task_id="t1", callable_name="pkg:fn")
        )
        assert job_id == "job-async-1"

        job = await sdk.get_job(job_id)
        assert job.state == "SUCCEEDED"

        cancelled = await sdk.cancel_job(job_id)
        assert cancelled is True

        run_id = await sdk.submit_run(RunSubmitRequest(run_id="r1", name="demo"))
        assert run_id == "run-async-1"

        run = await sdk.get_run(run_id)
        assert run.state == "RUNNING"


@pytest.mark.asyncio
async def test_async_client_team_crud() -> None:
    """Verify team list/get/create/delete and membership endpoints."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/v1/teams":
            return httpx.Response(200, json={"teams": [{"team_id": "alpha"}]})
        if request.method == "GET" and path == "/v1/teams/alpha":
            return httpx.Response(200, json={"team_id": "alpha", "members": []})
        if request.method == "POST" and path == "/v1/teams":
            body = json.loads(request.content.decode())
            return httpx.Response(201, json=body)
        if request.method == "PUT" and path == "/v1/teams/alpha/members/bob":
            body = json.loads(request.content.decode())
            return httpx.Response(200, json={"principal_id": "bob", **body})
        if request.method == "DELETE" and path == "/v1/teams/alpha/members/bob":
            return httpx.Response(200, json={"removed": True})
        if request.method == "DELETE" and path == "/v1/teams/alpha":
            return httpx.Response(200, json={"deleted": True})
        return httpx.Response(404, text=f"unexpected {request.method} {path}")

    async with _mock_async_client(handler) as inner:
        sdk = AsyncHttpHexaqueueClient(
            ClientConfig(base_url="http://controller.local"),
            client=inner,
        )
        assert await sdk.list_teams() == [{"team_id": "alpha"}]
        assert await sdk.get_team("alpha") == {"team_id": "alpha", "members": []}
        created = await sdk.create_team("beta", name="Beta", description="desc")
        assert created["team_id"] == "beta"
        member = await sdk.set_team_member("alpha", "bob", role="admin")
        assert member == {"principal_id": "bob", "role": "admin"}
        assert await sdk.remove_team_member("alpha", "bob") == {"removed": True}
        assert await sdk.delete_team("alpha") == {"deleted": True}


@pytest.mark.asyncio
async def test_async_client_cqrs_queries_and_commands() -> None:
    """Verify execute_query and execute_command dispatch canonical CQRS models."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/jobs/j-1":
            return httpx.Response(200, json={"job_id": "j-1", "state": "PENDING"})
        if path == "/v1/runs/r-1":
            return httpx.Response(200, json={"run_id": "r-1", "state": "PENDING"})
        if path == "/v1/jobs":
            return httpx.Response(200, json=[{"job_id": "j-1"}])
        if path == "/v1/runs":
            return httpx.Response(200, json=[{"run_id": "r-1"}])
        if path == "/v1/jobs/j-1/cancel":
            return httpx.Response(200, json={"cancelled": True})
        if path == "/v1/runs/r-1/cancel":
            return httpx.Response(200, json={"cancelled": True})
        return httpx.Response(404)

    async with _mock_async_client(handler) as inner:
        sdk = AsyncHttpHexaqueueClient(
            ClientConfig(base_url="http://controller.local"),
            client=inner,
        )
        job_res = await sdk.execute_query(GetJobQuery(job_id="j-1"))
        assert isinstance(job_res, JobStatusResponse)
        assert job_res.job_id == "j-1"

        run_res = await sdk.execute_query(GetRunStatusQuery(run_id="r-1"))
        assert isinstance(run_res, RunStatusResponse)
        assert run_res.run_id == "r-1"

        assert await sdk.execute_query(ListJobsQuery(run_id="r-1")) == [
            {"job_id": "j-1"}
        ]
        assert await sdk.execute_query(ListRunsQuery()) == [{"run_id": "r-1"}]
        assert await sdk.execute_command(CancelJobCommand(job_id="j-1")) is True
        assert await sdk.execute_command(CancelRunCommand(run_id="r-1")) == {
            "cancelled": True
        }

        with pytest.raises(TypeError, match="Unsupported CQRS query"):
            await sdk.execute_query(object())
        with pytest.raises(TypeError, match="Unsupported CQRS command"):
            await sdk.execute_command(object())


@pytest.mark.asyncio
async def test_async_client_error_mapping_and_owned_close() -> None:
    """Verify httpx transport errors map to ClientConnectionError and 4xx/5xx to ClientResponseError."""

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    async with _mock_async_client(boom) as inner:
        sdk = AsyncHttpHexaqueueClient(
            ClientConfig(base_url="http://controller.local"),
            client=inner,
        )
        with pytest.raises(ClientConnectionError, match="Hexaqueue request failed"):
            await sdk.list_teams()

    def denied(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="forbidden")

    async with _mock_async_client(denied) as inner:
        sdk = AsyncHttpHexaqueueClient(
            ClientConfig(base_url="http://controller.local"),
            client=inner,
        )
        with pytest.raises(ClientResponseError) as exc_info:
            await sdk.list_teams()
        assert exc_info.value.status_code == 403

    owned = AsyncHttpHexaqueueClient(ClientConfig(base_url="http://controller.local"))
    await owned.aclose()
    assert owned._client.is_closed
