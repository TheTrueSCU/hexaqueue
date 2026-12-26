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

    def close(self) -> None:
        """Close the underlying ``httpx.Client`` if owned by this instance."""
        if self._owns_client:
            self._client.close()


__all__ = [
    "HttpHexaqueueClient",
]
