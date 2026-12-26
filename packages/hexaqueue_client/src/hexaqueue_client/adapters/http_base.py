"""Shared pure-logic HTTP request/response helpers for sync and async Hexaqueue clients.

Notes/Architectural Intent:
    Centralizes header negotiation, CodecRegistry framing, error mapping, and
    DTO parsing so ``HttpHexaqueueClient`` and ``AsyncHttpHexaqueueClient``
    cannot drift on wire semantics.
"""

from __future__ import annotations

from typing import Any

import httpx

from hexaqueue_client.domain.models import (
    ClientConfig,
    ClientResponseError,
    JobStatusResponse,
    RunStatusResponse,
)
from hexaqueue_core.adapters.codec import CodecRegistry
from hexaqueue_core.domain.codec import ContentEncoding, PayloadContentType


class HttpClientCore:
    """Shared non-I/O protocol core for sync and async ``httpx`` Hexaqueue clients."""

    def __init__(
        self,
        config: ClientConfig | None = None,
        *,
        registry: CodecRegistry | None = None,
    ) -> None:
        """Initialize shared client configuration and codec registry.

        Args:
            config: Connection, auth, and codec negotiation settings.
            registry: Optional ``CodecRegistry`` for negotiated binary codecs.
        """
        self._config = config or ClientConfig()
        self._base_url = self._config.base_url.rstrip("/")
        self._registry = registry or CodecRegistry()

    def _build_default_headers(self) -> dict[str, str]:
        """Build default request headers from ``ClientConfig``."""
        headers: dict[str, str] = {"User-Agent": "hexaqueue-client"}
        if self._config.api_token:
            headers["Authorization"] = f"Bearer {self._config.api_token}"
        if self._config.user_id:
            headers["X-Hexaqueue-User"] = self._config.user_id
        if self._config.elevate:
            headers["X-Hexaqueue-Elevate"] = "true"
        return headers

    def _build_accept_headers(self) -> dict[str, str]:
        """Build ``Accept`` and ``Accept-Encoding`` headers for codec negotiation."""
        if self._config.prefer_msgpack:
            accept = f"{PayloadContentType.MSGPACK.value}, {PayloadContentType.JSON.value};q=0.9"
        else:
            accept = PayloadContentType.JSON.value
        headers = {"Accept": accept}
        if self._config.enable_compression:
            headers["Accept-Encoding"] = "gzip, identity;q=0.5"
        return headers

    def _prepare_request(
        self,
        payload: object | None = None,
    ) -> tuple[bytes | None, dict[str, str]]:
        """Encode optional request payload and assemble per-request headers.

        Args:
            payload: Optional Python object to encode via ``CodecRegistry``.

        Returns:
            Tuple of ``(encoded_bytes_or_none, headers_dict)``.
        """
        headers = self._build_accept_headers()
        if payload is None:
            return None, headers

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
        headers.update(encoded.headers())
        return encoded.data, headers

    def _decode_response(self, response: httpx.Response) -> Any:
        """Validate status code and decode a response body via ``CodecRegistry``.

        Args:
            response: Completed ``httpx.Response`` object.

        Returns:
            Decoded payload object, or ``{}`` for empty bodies.

        Raises:
            ClientResponseError: If HTTP status code is 400 or higher.
        """
        if response.status_code >= 400:
            raise ClientResponseError(response.status_code, response.text)
        if not response.content:
            return {}
        return self._registry.decode_request(
            response.content,
            content_type=response.headers.get("content-type"),
            content_encoding=response.headers.get("content-encoding"),
        )

    @staticmethod
    def _as_dict(data: Any) -> dict[str, object]:
        """Return ``data`` if it is a dict, otherwise an empty dict."""
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _parse_job_id(data: Any, fallback_id: str) -> str:
        """Extract assigned ``job_id`` (falling back to ``task_id`` or client ID)."""
        if isinstance(data, dict):
            return str(data.get("job_id") or data.get("task_id") or fallback_id)
        return fallback_id

    @staticmethod
    def _parse_job_status(job_id: str, data: Any) -> JobStatusResponse:
        """Map raw controller JSON/msgpack dict to ``JobStatusResponse``."""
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

    @staticmethod
    def _parse_cancelled(data: Any) -> bool:
        """Extract boolean cancellation flag from controller response."""
        if isinstance(data, dict):
            return bool(data.get("cancelled", True))
        return True

    @staticmethod
    def _parse_run_id(data: Any, fallback_id: str) -> str:
        """Extract assigned ``run_id`` (falling back to client-generated ID)."""
        if isinstance(data, dict):
            return str(data.get("run_id") or fallback_id)
        return fallback_id

    @staticmethod
    def _parse_run_status(run_id: str, data: Any) -> RunStatusResponse:
        """Map raw controller JSON/msgpack dict to ``RunStatusResponse``."""
        raw = data if isinstance(data, dict) else {}
        return RunStatusResponse(
            run_id=str(raw.get("run_id") or run_id),
            state=str(raw.get("state", "PENDING")).upper(),
            outcome=str(raw["outcome"]) if raw.get("outcome") else None,
            metadata=raw,
        )

    @staticmethod
    def _parse_teams(data: Any) -> list[dict[str, object]]:
        """Normalize team list payload from either list or ``{"teams": [...]}`` shape."""
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict) and isinstance(data.get("teams"), list):
            return [item for item in data["teams"] if isinstance(item, dict)]
        return []


__all__ = [
    "HttpClientCore",
]
