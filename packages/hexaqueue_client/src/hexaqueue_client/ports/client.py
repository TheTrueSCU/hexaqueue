"""Abstract port interface for Hexaqueue control-plane clients."""

from __future__ import annotations

from abc import ABC, abstractmethod

from hexaqueue_client.domain.models import (
    JobStatusResponse,
    JobSubmitRequest,
    RunStatusResponse,
    RunSubmitRequest,
)


class HexaqueueClientPort(ABC):
    """Typed client contract for submitting and inspecting Hexaqueue work."""

    @abstractmethod
    def submit_job(self, request: JobSubmitRequest) -> str:
        """Submit a job and return its assigned ``job_id``."""

    @abstractmethod
    def get_job(self, job_id: str) -> JobStatusResponse:
        """Fetch the current status snapshot for ``job_id``."""

    @abstractmethod
    def cancel_job(self, job_id: str) -> bool:
        """Request cancellation of ``job_id`` and return whether it was cancelled."""

    @abstractmethod
    def submit_run(self, request: RunSubmitRequest) -> str:
        """Submit a pipeline run and return its assigned ``run_id``."""

    @abstractmethod
    def get_run(self, run_id: str) -> RunStatusResponse:
        """Fetch the current status snapshot for ``run_id``."""

    @abstractmethod
    def list_teams(self) -> list[dict[str, object]]:
        """Return visible team descriptors from ``GET /v1/teams``."""

    @abstractmethod
    def close(self) -> None:
        """Release underlying HTTP connections or client resources."""


__all__ = [
    "HexaqueueClientPort",
]
