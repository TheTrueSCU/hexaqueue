"""Hermetic in-memory implementation of HexaqueueClientPort for testing."""

from __future__ import annotations

from hexaqueue_client.domain.models import (
    ClientResponseError,
    JobStatusResponse,
    JobSubmitRequest,
    RunStatusResponse,
    RunSubmitRequest,
)
from hexaqueue_client.ports.client import HexaqueueClientPort


class InMemoryHexaqueueClient(HexaqueueClientPort):
    """In-memory ``HexaqueueClientPort`` for unit and integration testing."""

    def __init__(self, *, teams: list[dict[str, object]] | None = None) -> None:
        """Initialize empty in-memory stores."""
        self._jobs: dict[str, JobStatusResponse] = {}
        self._runs: dict[str, RunStatusResponse] = {}
        self._teams: list[dict[str, object]] = list(teams or [])

    def submit_job(self, request: JobSubmitRequest) -> str:
        """Record a submitted job in PENDING state."""
        self._jobs[request.task_id] = JobStatusResponse(
            job_id=request.task_id,
            state="PENDING",
        )
        return request.task_id

    def complete_job(self, job_id: str, result: object = None) -> None:
        """Test helper marking a job COMPLETED with ``result``."""
        self._jobs[job_id] = JobStatusResponse(
            job_id=job_id,
            state="COMPLETED",
            result=result,
        )

    def get_job(self, job_id: str) -> JobStatusResponse:
        """Return stored job status or raise 404 ClientResponseError."""
        if job_id not in self._jobs:
            raise ClientResponseError(404, f"Unknown job_id '{job_id}'")
        return self._jobs[job_id]

    def cancel_job(self, job_id: str) -> bool:
        """Mark a pending job CANCELLED."""
        if job_id not in self._jobs:
            return False
        current = self._jobs[job_id]
        if current.state in ("COMPLETED", "FAILED", "CANCELLED"):
            return False
        self._jobs[job_id] = JobStatusResponse(job_id=job_id, state="CANCELLED")
        return True

    def submit_run(self, request: RunSubmitRequest) -> str:
        """Record a submitted pipeline run in PENDING state."""
        self._runs[request.run_id] = RunStatusResponse(
            run_id=request.run_id,
            state="PENDING",
            metadata={"name": request.name},
        )
        return request.run_id

    def get_run(self, run_id: str) -> RunStatusResponse:
        """Return stored run status or raise 404 ClientResponseError."""
        if run_id not in self._runs:
            raise ClientResponseError(404, f"Unknown run_id '{run_id}'")
        return self._runs[run_id]

    def list_teams(self) -> list[dict[str, object]]:
        """Return configured teams."""
        return list(self._teams)

    def close(self) -> None:
        """No-op for in-memory client."""


__all__ = [
    "InMemoryHexaqueueClient",
]
