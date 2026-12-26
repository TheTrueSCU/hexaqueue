"""HTTP executor transport delegating to hexaqueue-client."""

from __future__ import annotations

import json
from collections.abc import Callable

from hexaqueue_client import (
    ClientConfig,
    HexaqueueClientError,
    HexaqueueClientPort,
    HttpHexaqueueClient,
    JobSubmitRequest,
)
from hexaqueue_executors.domain.models import (
    ExecutorConfig,
    ExecutorSubmissionError,
    ExecutorTaskRequest,
    ExecutorTaskResult,
    ExecutorTaskState,
)
from hexaqueue_executors.ports.executor import ExecutorTransportPort


class HttpExecutorTransport(ExecutorTransportPort):
    """``ExecutorTransportPort`` backed by ``hexaqueue-client``.

    Notes/Architectural Intent:
        Delegates HTTP transport, auth headers, and negotiated binary framing
        to ``HexaqueueClientPort`` (``HttpHexaqueueClient`` by default) so
        ``hexaqueue-executors`` stays a thin execution adapter with zero
        duplicated REST logic.
    """

    def __init__(
        self,
        config: ExecutorConfig | None = None,
        *,
        client: HexaqueueClientPort | None = None,
    ) -> None:
        """Initialize the HTTP transport.

        Args:
            config: Executor connection configuration.
            client: Optional pre-configured ``HexaqueueClientPort``.
        """
        self._config = config or ExecutorConfig()
        self._client: HexaqueueClientPort = client or HttpHexaqueueClient(
            ClientConfig(
                base_url=self._config.cluster_url,
                timeout_seconds=self._config.request_timeout_seconds,
            )
        )

    def submit_task(
        self,
        request: ExecutorTaskRequest,
        fn: Callable[..., object],
        args: tuple[object, ...],
        kwargs: dict[str, object],
    ) -> str:
        """Submit a task payload via ``HexaqueueClientPort.submit_job``."""
        try:
            payload = json.loads(request.payload_json.decode("utf-8"))
            job_req = JobSubmitRequest(
                task_id=request.task_id,
                callable_name=request.callable_name,
                payload=payload if isinstance(payload, dict) else {"value": payload},
                pool=request.pool or self._config.pool,
                team_id=request.team_id or self._config.team_id,
            )
            return self._client.submit_job(job_req)
        except HexaqueueClientError as exc:
            raise ExecutorSubmissionError(str(exc)) from exc

    def poll_task(self, task_id: str) -> ExecutorTaskResult:
        """Poll job status via ``HexaqueueClientPort.get_job``."""
        try:
            status = self._client.get_job(task_id)
        except HexaqueueClientError as exc:
            raise ExecutorSubmissionError(str(exc)) from exc
        try:
            state = ExecutorTaskState(status.state.upper())
        except ValueError:
            state = ExecutorTaskState.PENDING
        result_bytes = (
            json.dumps(status.result).encode("utf-8")
            if status.result is not None
            else None
        )
        return ExecutorTaskResult(
            task_id=task_id,
            state=state,
            result_json=result_bytes,
            error_type=status.error_type,
            error_message=status.error_message,
        )

    def cancel_task(self, task_id: str) -> bool:
        """Cancel a job via ``HexaqueueClientPort.cancel_job``."""
        try:
            return self._client.cancel_job(task_id)
        except HexaqueueClientError as exc:
            raise ExecutorSubmissionError(str(exc)) from exc

    def close(self, *, wait: bool = True, cancel_pending: bool = False) -> None:
        """Close the underlying ``HexaqueueClientPort``."""
        self._client.close()


__all__ = [
    "HttpExecutorTransport",
]
