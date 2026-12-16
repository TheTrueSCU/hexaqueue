"""Domain models for cloud-agnostic infrastructure log queries and entries.

Notes/Architectural Intent:
    Defines immutable Pydantic models for querying post-termination worker
    systemd journal entries and VCN/VPC subnet flow logs without leaking
    cloud provider SDK types into the core domain.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "InfraLogEntry",
    "InfraLogQuery",
    "InfraLogQueryResult",
    "InfraLogSource",
]


class InfraLogSource(StrEnum):
    """Supported infrastructure log source categories."""

    ALL = "all"
    FLOW_LOG = "flow_log"
    WORKER_JOURNAL = "worker_journal"


class InfraLogQuery(BaseModel):
    """Typed filter specification for querying infrastructure logs.

    Notes/Architectural Intent:
        Constrains query bounds (limit, time window) at the domain boundary
        before delegating to provider-specific logging search adapters.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ip_address: str | None = Field(
        default=None, description="Optional source/destination IP filter"
    )
    limit: int = Field(
        default=100, ge=1, le=1000, description="Maximum log entries to return"
    )
    node_id: str | None = Field(
        default=None, description="Optional worker node ID or hostname filter"
    )
    since: datetime | None = Field(
        default=None, description="Inclusive UTC start timestamp"
    )
    source: InfraLogSource = Field(
        default=InfraLogSource.ALL, description="Infrastructure log source filter"
    )
    text: str | None = Field(
        default=None, description="Optional substring or keyword filter"
    )
    until: datetime | None = Field(
        default=None, description="Inclusive UTC end timestamp"
    )

    @model_validator(mode="after")
    def validate_time_window(self) -> Self:
        """Ensure ``since`` is not later than ``until`` when both are provided.

        Returns:
            Validated InfraLogQuery instance.

        Raises:
            ValueError: If ``since`` is strictly greater than ``until``.

        Notes/Architectural Intent:
            Prevents inverted time-range queries from reaching cloud logging APIs.
        """
        if (
            self.since is not None
            and self.until is not None
            and self.since > self.until
        ):
            msg = "since timestamp must be less than or equal to until timestamp"
            raise ValueError(msg)
        return self


class InfraLogEntry(BaseModel):
    """Normalized read-only infrastructure log record.

    Notes/Architectural Intent:
        Provides a uniform plain-text representation for CLI and Dashboard
        rendering regardless of whether the backing log came from OCI Logging,
        CloudWatch, or Cloud Logging.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ip_address: str | None = Field(
        default=None, description="Associated IP address, if applicable"
    )
    level: str | None = Field(
        default=None, description="Normalized severity or action (e.g. INFO, ACCEPT)"
    )
    message: str = Field(description="Plain-text log message payload")
    node_id: str | None = Field(
        default=None, description="Associated worker node ID or hostname"
    )
    raw_id: str | None = Field(
        default=None, description="Provider-specific opaque log record identifier"
    )
    source: InfraLogSource = Field(description="Originating log source category")
    timestamp: datetime = Field(description="UTC timestamp of the log event")


class InfraLogQueryResult(BaseModel):
    """Result envelope returned by an InfraLogQueryPort implementation.

    Notes/Architectural Intent:
        Distinguishes between 'logging disabled/unconfigured' and 'enabled with
        zero matching entries' so CLI and UI callers can render accurate status.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = Field(
        default=True,
        description="Whether an infrastructure log backend is active and configured",
    )
    entries: tuple[InfraLogEntry, ...] = Field(
        default=(), description="Chronologically ordered log entries"
    )
    provider: str = Field(
        default="none", description="Normalized provider label (e.g. oci, none)"
    )
    status_message: str = Field(
        default="", description="Human-readable status or disablement reason"
    )
