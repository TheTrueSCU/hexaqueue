"""Zero-dependency HTTP transport submitting executor tasks to hexaqueue-server."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable

from hexaqueue_executors.domain.models import (
    ExecutorConfig,
    ExecutorSubmissionError,
    ExecutorTaskRequest,
    ExecutorTaskResult,
    ExecutorTaskState,
)
from hexaqueue_executors.ports.executor import ExecutorTransportPort


class HttpExecutorTransport(ExecutorTransportPort):
    """Stdlib HTTP ``ExecutorTransportPort`` targeting a Hexaqueue controller.

    Notes/Architectural Intent:
        Uses Python's standard library ``urllib.request`` so installing
        ``hexaqueue-executors`` requires zero heavy third-party dependencies.
    """

    def __init__(self, config: ExecutorConfig | None = None) -> None:
        """Initialize the HTTP transport.

        Args:
            config: Executor connection configuration.
        """
        self._config = config or ExecutorConfig()
        self._base_url = self._config.cluster_url.rstrip("/")

    def _request_json(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
    ) -> dict[str, object]:
        """Issue a JSON HTTP request against the configured controller URL."""
        url = f"{self._base_url}{path}"
        if not url.startswith(("http://", "https://")):
            raise ExecutorSubmissionError(
                f"Unsupported URL scheme for Hexaqueue controller: '{url}'"
            )
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(  # noqa: S310
            url,
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(  # noqa: S310
                req,
                timeout=self._config.request_timeout_seconds,
            ) as resp:
                raw = resp.read()
        except urllib.error.URLError as exc:
            raise ExecutorSubmissionError(
                f"Hexaqueue controller request failed ({method} {url}): {exc}"
            ) from exc
        if not raw:
            return {}
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {"value": parsed}

    def submit_task(
        self,
        request: ExecutorTaskRequest,
        fn: Callable[..., object],
        args: tuple[object, ...],
        kwargs: dict[str, object],
    ) -> str:
        """Submit a task payload to ``POST /v1/jobs``."""
        envelope = {
            "task_id": request.task_id,
            "callable": request.callable_name,
            "pool": request.pool or self._config.pool,
            "team_id": request.team_id or self._config.team_id,
            "payload": json.loads(request.payload_json.decode("utf-8")),
        }
        data = self._request_json(
            "POST",
            "/v1/jobs",
            body=json.dumps(envelope).encode("utf-8"),
        )
        return str(data.get("job_id") or data.get("task_id") or request.task_id)

    def poll_task(self, task_id: str) -> ExecutorTaskResult:
        """Poll ``GET /v1/jobs/{task_id}`` and map to ``ExecutorTaskResult``."""
        data = self._request_json("GET", f"/v1/jobs/{task_id}")
        raw_state = str(data.get("state", "PENDING")).upper()
        try:
            state = ExecutorTaskState(raw_state)
        except ValueError:
            state = ExecutorTaskState.PENDING
        result_raw = data.get("result")
        result_bytes = (
            json.dumps(result_raw).encode("utf-8") if result_raw is not None else None
        )
        error_type = str(data["error_type"]) if data.get("error_type") else None
        error_message = (
            str(data["error_message"]) if data.get("error_message") else None
        )
        return ExecutorTaskResult(
            task_id=task_id,
            state=state,
            result_json=result_bytes,
            error_type=error_type,
            error_message=error_message,
        )

    def cancel_task(self, task_id: str) -> bool:
        """Send ``POST /v1/jobs/{task_id}/cancel`` to cancel a pending job."""
        data = self._request_json("POST", f"/v1/jobs/{task_id}/cancel")
        return bool(data.get("cancelled", True))

    def close(self, *, wait: bool = True, cancel_pending: bool = False) -> None:
        """Close the stateless HTTP transport (no-op)."""


__all__ = [
    "HttpExecutorTransport",
]
