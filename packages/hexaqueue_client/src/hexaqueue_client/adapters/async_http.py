"""Concrete asynchronous HTTP client SDK backed by httpx and Hexaqueue's CodecRegistry."""

from __future__ import annotations

from types import TracebackType
from typing import Any

import httpx

from hexaqueue_client.adapters.http_base import HttpClientCore
from hexaqueue_client.domain.models import (
    ClientConfig,
    ClientConnectionError,
    JobStatusResponse,
    JobSubmitRequest,
    RunStatusResponse,
    RunSubmitRequest,
)
from hexaqueue_core.adapters.codec import CodecRegistry
from hexaqueue_core.domain.cqrs import (
    CancelJobCommand,
    CancelRunCommand,
    GetJobQuery,
    GetRunStatusQuery,
    ListJobsQuery,
    ListRunsQuery,
)


class AsyncHttpHexaqueueClient(HttpClientCore):
    """Typed asynchronous ``httpx`` client targeting a Hexaqueue controller API.

    Notes/Architectural Intent:
        Mirrors ``HttpHexaqueueClient`` for async callers such as
        ``pytest-hexaqueue``, ``hexastack-events``, and ``hexaqueue-dashboard``
        while reusing ``HttpClientCore`` for header negotiation, codec framing,
        error mapping, and DTO parsing.
    """

    def __init__(
        self,
        config: ClientConfig | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        registry: CodecRegistry | None = None,
    ) -> None:
        """Initialize the asynchronous HTTP client.

        Args:
            config: Connection and framing settings.
            client: Optional pre-configured ``httpx.AsyncClient`` (e.g. ``MockTransport``).
            registry: Optional ``CodecRegistry`` for negotiated binary codecs.
        """
        super().__init__(config, registry=registry)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._config.timeout_seconds,
            headers=self._build_default_headers(),
        )

    async def __aenter__(self) -> AsyncHttpHexaqueueClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        payload: object | None = None,
    ) -> Any:
        content, headers = self._prepare_request(payload)
        try:
            response = await self._client.request(
                method,
                f"{self._base_url}{path}",
                content=content,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise ClientConnectionError(
                f"Hexaqueue request failed ({method} {path}): {exc}"
            ) from exc
        return self._decode_response(response)

    async def submit_job(self, request: JobSubmitRequest) -> str:
        """Submit a job via ``POST /v1/jobs``."""
        data = await self._request("POST", "/v1/jobs", payload=request.to_dict())
        return self._parse_job_id(data, request.task_id)

    async def get_job(self, job_id: str) -> JobStatusResponse:
        """Fetch job status via ``GET /v1/jobs/{job_id}``."""
        data = await self._request("GET", f"/v1/jobs/{job_id}")
        return self._parse_job_status(job_id, data)

    async def cancel_job(self, job_id: str) -> bool:
        """Cancel a job via ``POST /v1/jobs/{job_id}/cancel``."""
        data = await self._request("POST", f"/v1/jobs/{job_id}/cancel")
        return self._parse_cancelled(data)

    async def submit_run(self, request: RunSubmitRequest) -> str:
        """Submit a pipeline run via ``POST /v1/runs``."""
        data = await self._request("POST", "/v1/runs", payload=request.to_dict())
        return self._parse_run_id(data, request.run_id)

    async def get_run(self, run_id: str) -> RunStatusResponse:
        """Fetch run status via ``GET /v1/runs/{run_id}``."""
        data = await self._request("GET", f"/v1/runs/{run_id}")
        return self._parse_run_status(run_id, data)

    async def list_teams(self) -> list[dict[str, object]]:
        """List teams via ``GET /v1/teams``."""
        return self._parse_teams(await self._request("GET", "/v1/teams"))

    async def get_team(self, team_id: str) -> dict[str, object]:
        """Fetch team metadata and members via ``GET /v1/teams/{team_id}``."""
        return self._as_dict(await self._request("GET", f"/v1/teams/{team_id}"))

    async def create_team(
        self,
        team_id: str,
        *,
        name: str,
        description: str = "",
    ) -> dict[str, object]:
        """Create a team via ``POST /v1/teams``."""
        data = await self._request(
            "POST",
            "/v1/teams",
            payload={"team_id": team_id, "name": name, "description": description},
        )
        return self._as_dict(data)

    async def delete_team(self, team_id: str) -> dict[str, object]:
        """Delete a team via ``DELETE /v1/teams/{team_id}``."""
        return self._as_dict(await self._request("DELETE", f"/v1/teams/{team_id}"))

    async def set_team_member(
        self,
        team_id: str,
        principal_id: str,
        *,
        role: str = "member",
    ) -> dict[str, object]:
        """Add or update a team member via ``PUT /v1/teams/{team_id}/members/{principal_id}``."""
        data = await self._request(
            "PUT",
            f"/v1/teams/{team_id}/members/{principal_id}",
            payload={"role": role},
        )
        return self._as_dict(data)

    async def remove_team_member(
        self,
        team_id: str,
        principal_id: str,
    ) -> dict[str, object]:
        """Remove a team member via ``DELETE /v1/teams/{team_id}/members/{principal_id}``."""
        return self._as_dict(
            await self._request("DELETE", f"/v1/teams/{team_id}/members/{principal_id}")
        )

    async def execute_query(self, query: object) -> object:
        """Dispatch a canonical ``hexaqueue_core.domain.cqrs`` query over HTTP.

        Args:
            query: Instance of ``GetJobQuery``, ``GetRunStatusQuery``,
                ``ListJobsQuery``, or ``ListRunsQuery``.

        Returns:
            Typed status DTO or raw JSON/MessagePack list response.

        Raises:
            TypeError: If ``query`` is not a supported CQRS query model.
        """
        if isinstance(query, GetJobQuery):
            return await self.get_job(query.job_id)
        if isinstance(query, GetRunStatusQuery):
            return await self.get_run(query.run_id)
        if isinstance(query, ListJobsQuery):
            path = f"/v1/jobs?run_id={query.run_id}" if query.run_id else "/v1/jobs"
            return await self._request("GET", path)
        if isinstance(query, ListRunsQuery):
            return await self._request("GET", "/v1/runs")
        raise TypeError(f"Unsupported CQRS query type: {type(query).__name__}")

    async def execute_command(self, command: object) -> object:
        """Dispatch a canonical ``hexaqueue_core.domain.cqrs`` command over HTTP.

        Args:
            command: Instance of ``CancelJobCommand`` or ``CancelRunCommand``.

        Returns:
            Boolean cancellation outcome or controller response dictionary.

        Raises:
            TypeError: If ``command`` is not a supported CQRS command model.
        """
        if isinstance(command, CancelJobCommand):
            return await self.cancel_job(command.job_id)
        if isinstance(command, CancelRunCommand):
            return await self._request("POST", f"/v1/runs/{command.run_id}/cancel")
        raise TypeError(f"Unsupported CQRS command type: {type(command).__name__}")

    async def aclose(self) -> None:
        """Close the underlying ``httpx.AsyncClient`` if owned by this instance."""
        if self._owns_client:
            await self._client.aclose()


__all__ = [
    "AsyncHttpHexaqueueClient",
]
