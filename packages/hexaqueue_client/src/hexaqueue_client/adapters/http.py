"""Concrete synchronous HTTP client SDK backed by httpx and Hexaqueue's CodecRegistry."""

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
from hexaqueue_client.ports.client import HexaqueueClientPort
from hexaqueue_core.adapters.codec import CodecRegistry
from hexaqueue_core.domain.cqrs import (
    CancelJobCommand,
    CancelRunCommand,
    GetJobQuery,
    GetRunStatusQuery,
    ListJobsQuery,
    ListRunsQuery,
)


class HttpHexaqueueClient(HttpClientCore, HexaqueueClientPort):
    """Typed synchronous ``httpx`` client targeting a Hexaqueue controller API.

    Notes/Architectural Intent:
        Unifies job, run, and team REST calls behind a single typed SDK with
        optional ``CodecRegistry`` negotiation (``application/msgpack`` and
        compression framing) while sharing protocol logic with
        ``AsyncHttpHexaqueueClient`` via ``HttpClientCore``.
    """

    def __init__(
        self,
        config: ClientConfig | None = None,
        *,
        client: httpx.Client | None = None,
        registry: CodecRegistry | None = None,
    ) -> None:
        """Initialize the synchronous HTTP client.

        Args:
            config: Connection and framing settings.
            client: Optional pre-configured ``httpx.Client`` (e.g. ``MockTransport``).
            registry: Optional ``CodecRegistry`` for negotiated binary codecs.
        """
        super().__init__(config, registry=registry)
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self._base_url,
            timeout=self._config.timeout_seconds,
            headers=self._build_default_headers(),
        )

    def __enter__(self) -> HttpHexaqueueClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: object | None = None,
    ) -> Any:
        content, headers = self._prepare_request(payload)
        try:
            response = self._client.request(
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

    def submit_job(self, request: JobSubmitRequest) -> str:
        """Submit a job via ``POST /v1/jobs``."""
        data = self._request("POST", "/v1/jobs", payload=request.to_dict())
        return self._parse_job_id(data, request.task_id)

    def get_job(self, job_id: str) -> JobStatusResponse:
        """Fetch job status via ``GET /v1/jobs/{job_id}``."""
        data = self._request("GET", f"/v1/jobs/{job_id}")
        return self._parse_job_status(job_id, data)

    def cancel_job(self, job_id: str) -> bool:
        """Cancel a job via ``POST /v1/jobs/{job_id}/cancel``."""
        data = self._request("POST", f"/v1/jobs/{job_id}/cancel")
        return self._parse_cancelled(data)

    def submit_run(self, request: RunSubmitRequest) -> str:
        """Submit a pipeline run via ``POST /v1/runs``."""
        data = self._request("POST", "/v1/runs", payload=request.to_dict())
        return self._parse_run_id(data, request.run_id)

    def get_run(self, run_id: str) -> RunStatusResponse:
        """Fetch run status via ``GET /v1/runs/{run_id}``."""
        data = self._request("GET", f"/v1/runs/{run_id}")
        return self._parse_run_status(run_id, data)

    def list_teams(self) -> list[dict[str, object]]:
        """List teams via ``GET /v1/teams``."""
        return self._parse_teams(self._request("GET", "/v1/teams"))

    def get_team(self, team_id: str) -> dict[str, object]:
        """Fetch team metadata and members via ``GET /v1/teams/{team_id}``."""
        return self._as_dict(self._request("GET", f"/v1/teams/{team_id}"))

    def create_team(
        self,
        team_id: str,
        *,
        name: str,
        description: str = "",
    ) -> dict[str, object]:
        """Create a team via ``POST /v1/teams``."""
        data = self._request(
            "POST",
            "/v1/teams",
            payload={"team_id": team_id, "name": name, "description": description},
        )
        return self._as_dict(data)

    def delete_team(self, team_id: str) -> dict[str, object]:
        """Delete a team via ``DELETE /v1/teams/{team_id}``."""
        return self._as_dict(self._request("DELETE", f"/v1/teams/{team_id}"))

    def set_team_member(
        self,
        team_id: str,
        principal_id: str,
        *,
        role: str = "member",
    ) -> dict[str, object]:
        """Add or update a team member via ``PUT /v1/teams/{team_id}/members/{principal_id}``."""
        data = self._request(
            "PUT",
            f"/v1/teams/{team_id}/members/{principal_id}",
            payload={"role": role},
        )
        return self._as_dict(data)

    def remove_team_member(
        self,
        team_id: str,
        principal_id: str,
    ) -> dict[str, object]:
        """Remove a team member via ``DELETE /v1/teams/{team_id}/members/{principal_id}``."""
        return self._as_dict(
            self._request("DELETE", f"/v1/teams/{team_id}/members/{principal_id}")
        )

    def execute_query(self, query: object) -> object:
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
            return self.get_job(query.job_id)
        if isinstance(query, GetRunStatusQuery):
            return self.get_run(query.run_id)
        if isinstance(query, ListJobsQuery):
            path = f"/v1/jobs?run_id={query.run_id}" if query.run_id else "/v1/jobs"
            return self._request("GET", path)
        if isinstance(query, ListRunsQuery):
            return self._request("GET", "/v1/runs")
        raise TypeError(f"Unsupported CQRS query type: {type(query).__name__}")

    def execute_command(self, command: object) -> object:
        """Dispatch a canonical ``hexaqueue_core.domain.cqrs`` command over HTTP.

        Args:
            command: Instance of ``CancelJobCommand`` or ``CancelRunCommand``.

        Returns:
            Boolean cancellation outcome or controller response dictionary.

        Raises:
            TypeError: If ``command`` is not a supported CQRS command model.
        """
        if isinstance(command, CancelJobCommand):
            return self.cancel_job(command.job_id)
        if isinstance(command, CancelRunCommand):
            return self._request("POST", f"/v1/runs/{command.run_id}/cancel")
        raise TypeError(f"Unsupported CQRS command type: {type(command).__name__}")

    def login(
        self,
        username: str,
        password: str,
        *,
        device_label: str | None = None,
        os_name: str | None = None,
    ) -> dict[str, object]:
        """Authenticate against ``POST /auth/login`` (or ``/dashboard/auth/login``)."""
        body: dict[str, object] = {"username": username, "password": password}
        if device_label:
            body["device_label"] = device_label
        if os_name:
            body["os_name"] = os_name
        data = self._request("POST", "/auth/login", payload=body)
        return data if isinstance(data, dict) else {}

    def auth_me(self) -> dict[str, object]:
        """Inspect the currently authenticated principal via ``GET /auth/me``."""
        data = self._request("GET", "/auth/me")
        return data if isinstance(data, dict) else {}

    def rotate_password(
        self,
        username: str,
        current_secret: str,
        new_secret: str,
    ) -> dict[str, object]:
        """Rotate a principal password via ``POST /dashboard/auth/rotate-password``."""
        data = self._request(
            "POST",
            "/dashboard/auth/rotate-password",
            payload={
                "username": username,
                "current_secret": current_secret,
                "new_secret": new_secret,
            },
        )
        return data if isinstance(data, dict) else {}

    def close(self) -> None:
        """Close the underlying ``httpx.Client`` if owned by this instance."""
        if self._owns_client:
            self._client.close()


__all__ = [
    "HttpHexaqueueClient",
]
