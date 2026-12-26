"""Concrete HTTP client SDK backed by httpx and Hexaqueue's CodecRegistry."""

from __future__ import annotations

from types import TracebackType
from typing import Any

import httpx

from hexaqueue_client.domain.models import (
    ClientConfig,
    ClientConnectionError,
    ClientResponseError,
    JobStatusResponse,
    JobSubmitRequest,
    RunStatusResponse,
    RunSubmitRequest,
)
from hexaqueue_client.ports.client import HexaqueueClientPort
from hexaqueue_core.adapters.codec import CodecRegistry
from hexaqueue_core.domain.codec import ContentEncoding, PayloadContentType
from hexaqueue_core.domain.cqrs import (
    CancelJobCommand,
    CancelRunCommand,
    GetJobQuery,
    GetRunStatusQuery,
    ListJobsQuery,
    ListRunsQuery,
)


class HttpHexaqueueClient(HexaqueueClientPort):
    """Typed ``httpx`` client targeting a Hexaqueue controller API.

    Notes/Architectural Intent:
        Unifies job, run, and team REST calls behind a single typed SDK with
        optional ``CodecRegistry`` negotiation (``application/msgpack`` and
        compression framing) while preserving JSON-only backward compatibility.
    """

    def __init__(
        self,
        config: ClientConfig | None = None,
        *,
        client: httpx.Client | None = None,
        registry: CodecRegistry | None = None,
    ) -> None:
        """Initialize the HTTP client.

        Args:
            config: Connection and framing settings.
            client: Optional pre-configured ``httpx.Client`` (e.g. ``MockTransport``).
            registry: Optional ``CodecRegistry`` for negotiated binary codecs.
        """
        self._config = config or ClientConfig()
        self._base_url = self._config.base_url.rstrip("/")
        self._registry = registry or CodecRegistry()
        self._owns_client = client is None
        default_headers: dict[str, str] = {"User-Agent": "hexaqueue-client"}
        if self._config.api_token:
            default_headers["Authorization"] = f"Bearer {self._config.api_token}"
        if self._config.user_id:
            default_headers["X-Hexaqueue-User"] = self._config.user_id
        if self._config.elevate:
            default_headers["X-Hexaqueue-Elevate"] = "true"
        self._client = client or httpx.Client(
            base_url=self._base_url,
            timeout=self._config.timeout_seconds,
            headers=default_headers,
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

    def _build_accept_headers(self) -> dict[str, str]:
        if self._config.prefer_msgpack:
            accept = f"{PayloadContentType.MSGPACK.value}, {PayloadContentType.JSON.value};q=0.9"
        else:
            accept = PayloadContentType.JSON.value
        headers = {"Accept": accept}
        if self._config.enable_compression:
            headers["Accept-Encoding"] = "gzip, identity;q=0.5"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: object | None = None,
    ) -> Any:
        headers = self._build_accept_headers()
        content: bytes | None = None
        if payload is not None:
            accept_enc = (
                ContentEncoding.GZIP.value
                if self._config.enable_compression
                else ContentEncoding.IDENTITY.value
            )
            encoded = self._registry.encode_for_accept(
                payload,
                accept=(
                    PayloadContentType.MSGPACK.value
                    if self._config.prefer_msgpack
                    else PayloadContentType.JSON.value
                ),
                accept_encoding=accept_enc,
                default=PayloadContentType.JSON,
            )
            content = encoded.data
            headers.update(encoded.headers())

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

        if response.status_code >= 400:
            raise ClientResponseError(response.status_code, response.text)

        if not response.content:
            return {}
        return self._registry.decode_request(
            response.content,
            content_type=response.headers.get("content-type"),
            content_encoding=response.headers.get("content-encoding"),
        )

    def submit_job(self, request: JobSubmitRequest) -> str:
        """Submit a job via ``POST /v1/jobs``."""
        data = self._request("POST", "/v1/jobs", payload=request.to_dict())
        if isinstance(data, dict):
            return str(data.get("job_id") or data.get("task_id") or request.task_id)
        return request.task_id

    def get_job(self, job_id: str) -> JobStatusResponse:
        """Fetch job status via ``GET /v1/jobs/{job_id}``."""
        data = self._request("GET", f"/v1/jobs/{job_id}")
        raw = data if isinstance(data, dict) else {}
        return JobStatusResponse(
            job_id=str(raw.get("job_id") or job_id),
            state=str(raw.get("state", "PENDING")).upper(),
            result=raw.get("result"),
            error_type=str(raw["error_type"]) if raw.get("error_type") else None,
            error_message=(
                str(raw["error_message"]) if raw.get("error_message") else None
            ),
        )

    def cancel_job(self, job_id: str) -> bool:
        """Cancel a job via ``POST /v1/jobs/{job_id}/cancel``."""
        data = self._request("POST", f"/v1/jobs/{job_id}/cancel")
        if isinstance(data, dict):
            return bool(data.get("cancelled", True))
        return True

    def submit_run(self, request: RunSubmitRequest) -> str:
        """Submit a pipeline run via ``POST /v1/runs``."""
        data = self._request("POST", "/v1/runs", payload=request.to_dict())
        if isinstance(data, dict):
            return str(data.get("run_id") or request.run_id)
        return request.run_id

    def get_run(self, run_id: str) -> RunStatusResponse:
        """Fetch run status via ``GET /v1/runs/{run_id}``."""
        data = self._request("GET", f"/v1/runs/{run_id}")
        raw = data if isinstance(data, dict) else {}
        return RunStatusResponse(
            run_id=str(raw.get("run_id") or run_id),
            state=str(raw.get("state", "PENDING")).upper(),
            outcome=str(raw["outcome"]) if raw.get("outcome") else None,
            metadata=raw,
        )

    def list_teams(self) -> list[dict[str, object]]:
        """List teams via ``GET /v1/teams``."""
        data = self._request("GET", "/v1/teams")
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict) and isinstance(data.get("teams"), list):
            return [item for item in data["teams"] if isinstance(item, dict)]
        return []

    def get_team(self, team_id: str) -> dict[str, object]:
        """Fetch team metadata and members via ``GET /v1/teams/{team_id}``."""
        data = self._request("GET", f"/v1/teams/{team_id}")
        return data if isinstance(data, dict) else {}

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
        return data if isinstance(data, dict) else {}

    def delete_team(self, team_id: str) -> dict[str, object]:
        """Delete a team via ``DELETE /v1/teams/{team_id}``."""
        data = self._request("DELETE", f"/v1/teams/{team_id}")
        return data if isinstance(data, dict) else {}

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
        return data if isinstance(data, dict) else {}

    def remove_team_member(
        self,
        team_id: str,
        principal_id: str,
    ) -> dict[str, object]:
        """Remove a team member via ``DELETE /v1/teams/{team_id}/members/{principal_id}``."""
        data = self._request(
            "DELETE",
            f"/v1/teams/{team_id}/members/{principal_id}",
        )
        return data if isinstance(data, dict) else {}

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
