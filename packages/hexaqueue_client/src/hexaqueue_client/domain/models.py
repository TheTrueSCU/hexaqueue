"""Pure domain models and errors for the Hexaqueue Python client SDK.

Notes/Architectural Intent:
    Defines immutable configuration and request/response DTOs with zero HTTP
    transport coupling so downstream callers (``hexaqueue-executors``,
    ``hexastack-flow``, CLIs, and dashboards) share identical typed contracts.
"""

from __future__ import annotations

from dataclasses import dataclass, field


class HexaqueueClientError(RuntimeError):
    """Base exception raised by ``hexaqueue-client``."""


class ClientConnectionError(HexaqueueClientError):
    """Raised when the Hexaqueue controller cannot be reached."""


class ClientResponseError(HexaqueueClientError):
    """Raised when the controller returns a non-2xx HTTP status code."""

    def __init__(self, status_code: int, message: str) -> None:
        """Initialize with HTTP status code and response detail."""
        super().__init__(f"HTTP {status_code}: {message}")
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True)
class ClientConfig:
    """Connection and framing settings for ``HttpHexaqueueClient``."""

    base_url: str = "http://localhost:8000"
    api_token: str | None = None
    user_id: str | None = None
    elevate: bool = False
    timeout_seconds: float = 30.0
    prefer_msgpack: bool = False
    enable_compression: bool = False

    def __post_init__(self) -> None:
        """Validate client configuration invariants.

        Raises:
            ValueError: If ``base_url`` is empty, lacks an HTTP(S) scheme, or
                ``timeout_seconds`` is non-positive.
        """
        url = self.base_url.strip()
        if not url:
            raise ValueError("ClientConfig.base_url must not be empty.")
        if not url.startswith(("http://", "https://")):
            raise ValueError(
                f"ClientConfig.base_url must start with http:// or https://, got '{url}'."
            )
        if self.timeout_seconds <= 0:
            raise ValueError("ClientConfig.timeout_seconds must be positive.")


@dataclass(frozen=True)
class JobSubmitRequest:
    """Typed payload submitted to ``POST /v1/jobs``."""

    task_id: str
    callable_name: str
    payload: dict[str, object] = field(default_factory=dict)
    pool: str | None = None
    team_id: str | None = None
    owner: str | None = None
    tags: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize request into a JSON/MessagePack-ready dictionary."""
        return {
            "task_id": self.task_id,
            "callable": self.callable_name,
            "payload": self.payload,
            "pool": self.pool,
            "team_id": self.team_id,
            "owner": self.owner,
            "tags": list(self.tags),
        }


@dataclass(frozen=True)
class JobStatusResponse:
    """Typed snapshot returned by ``GET /v1/jobs/{job_id}``."""

    job_id: str
    state: str
    result: object | None = None
    error_type: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class RunSubmitRequest:
    """Typed payload submitted to ``POST /v1/runs``."""

    run_id: str
    name: str
    jobs: tuple[dict[str, object], ...] = ()
    owner: str | None = None
    team_id: str | None = None
    tags: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize run submission payload into a dictionary."""
        return {
            "run_id": self.run_id,
            "name": self.name,
            "jobs": list(self.jobs),
            "owner": self.owner,
            "team_id": self.team_id,
            "tags": list(self.tags),
        }


@dataclass(frozen=True)
class RunStatusResponse:
    """Typed snapshot returned by ``GET /v1/runs/{run_id}``."""

    run_id: str
    state: str
    outcome: str | None = None
    metadata: dict[str, object] = field(default_factory=dict)


__all__ = [
    "ClientConfig",
    "ClientConnectionError",
    "ClientResponseError",
    "HexaqueueClientError",
    "JobStatusResponse",
    "JobSubmitRequest",
    "RunStatusResponse",
    "RunSubmitRequest",
]
