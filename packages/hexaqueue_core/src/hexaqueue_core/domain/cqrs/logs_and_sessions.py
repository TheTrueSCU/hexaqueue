"""Interactive session and job log streaming/upload CQRS contracts."""

from hexastack_core.domain import Command, Query
from pydantic import BaseModel, ConfigDict, Field

from hexaqueue_core.domain.lifecycle import TerminalOutcome
from hexaqueue_core.domain.retention import LogRetentionPolicy


class CreatePtySessionCommand(Command):
    """Command to request an interactive pseudo-terminal session inside a running job.

    Args:
        job_id: Target job identifier.
        session_id: Unique interactive session identifier.
        command: Command vector to execute in PTY.
        user_id: Identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
        rows: Initial terminal rows.
        cols: Initial terminal columns.
        term_type: Emulated terminal capability string.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cols: int = Field(default=80, ge=1, le=1000, description="Terminal columns")
    command: list[str] = Field(
        default_factory=lambda: ["/bin/bash"],
        description="Command vector to spawn",
    )
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    job_id: str = Field(default="", description="Target running job identifier")
    rows: int = Field(default=24, ge=1, le=1000, description="Terminal rows")
    session_id: str = Field(
        default="", description="Unique interactive session identifier"
    )
    term_type: str = Field(
        default="xterm-256color", description="TERM environment string"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class CreateBastionSessionCommand(Command):
    """Command to launch a secure bastion shell session on a worker compute node.

    Args:
        node_id: Identifier of target compute node.
        session_id: Unique interactive session identifier.
        user_id: Identity of requesting operator.
        elevate: Explicit administrative privilege elevation flag.
        rows: Initial terminal rows.
        cols: Initial terminal columns.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cols: int = Field(default=80, ge=1, le=1000, description="Terminal columns")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    node_id: str = Field(description="Target compute worker node identifier")
    rows: int = Field(default=24, ge=1, le=1000, description="Terminal rows")
    session_id: str = Field(description="Unique interactive session identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


class GetLogsQuery(Query):
    """Query to retrieve historical execution logs for a job.

    Args:
        job_id: Unique job identifier.
        tail: Optional count of trailing lines/chunks to fetch.
        user_id: Identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    job_id: str = Field(description="Job identifier")
    tail: int | None = Field(default=None, ge=1, description="Tail chunk count")
    user_id: str = Field(default="default", description="Requesting user identity")


class StreamLogsQuery(Query):
    """Query to stream execution logs in real-time.

    Args:
        job_id: Unique job identifier.
        follow: Whether to hold connection open for live logs.
        tail: Optional historical lines count.
        user_id: Identity of requesting user.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    follow: bool = Field(default=False, description="Live follow streaming flag")
    job_id: str = Field(description="Job identifier")
    tail: int | None = Field(default=None, ge=1, description="Tail chunk count")
    user_id: str = Field(default="default", description="Requesting user identity")


class RequestLogUploadUrlCommand(Command):
    """Command from worker to request a presigned write URL for job logs.

    Args:
        job_id: Unique job identifier.
        outcome: TerminalOutcome of the job execution.
        size_bytes: Estimated size in bytes of compressed log payload.
        expires_in_seconds: Expiration TTL for presigned upload URL.
        user_id: Identity of submitting worker or user.
        elevate: Explicit administrative elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    expires_in_seconds: int = Field(
        default=300, ge=30, le=3600, description="Upload URL expiration TTL"
    )
    job_id: str = Field(description="Job identifier")
    outcome: TerminalOutcome = Field(description="Terminal execution outcome")
    size_bytes: int = Field(default=0, ge=0, description="Estimated log payload bytes")
    user_id: str = Field(default="default", description="Requesting user identity")


class PresignedUploadToken(BaseModel):
    """Presigned upload token and retention metadata returned to worker.

    Args:
        job_id: Unique job identifier.
        upload_url: Preauthenticated write endpoint (e.g. S3 PUT URL).
        storage_key: Cloud object storage destination key.
        retention_policy: Differential retention policy and tags applied.
        expires_in_seconds: Validity TTL for presigned upload link.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    expires_in_seconds: int = Field(description="Upload URL validity in seconds")
    job_id: str = Field(description="Job identifier")
    retention_policy: LogRetentionPolicy = Field(
        description="Applied differential retention policy"
    )
    storage_key: str = Field(description="Cloud storage object key")
    upload_url: str = Field(description="Direct presigned PUT endpoint")


class NotifyLogUploadCompleteCommand(Command):
    """Command notifying the server that worker finished uploading log payload.

    Args:
        job_id: Unique job identifier.
        storage_key: Cloud object storage key where logs were stored.
        sha256_checksum: Optional SHA-256 digest of uploaded log payload.
        size_bytes: Actual size in bytes of uploaded log payload.
        user_id: Identity of submitting worker or user.
        elevate: Explicit administrative elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    job_id: str = Field(description="Job identifier")
    sha256_checksum: str | None = Field(
        default=None, description="Hexadecimal SHA-256 digest"
    )
    size_bytes: int = Field(default=0, ge=0, description="Payload size in bytes")
    storage_key: str = Field(description="Cloud storage destination key")
    user_id: str = Field(default="default", description="Requesting user identity")


class GetJobLogDownloadUrlQuery(Query):
    """Query to resolve a direct presigned read URL for client log streaming.

    Args:
        job_id: Unique job identifier.
        expires_in_seconds: Download URL expiration TTL in seconds.
        user_id: Identity of requesting user.
        elevate: Explicit administrative elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    expires_in_seconds: int = Field(
        default=900, ge=30, le=86400, description="Download URL expiration TTL"
    )
    job_id: str = Field(description="Job identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


class PresignedDownloadUrl(BaseModel):
    """Preauthenticated download URL descriptor returned to client.

    Args:
        job_id: Unique job identifier.
        download_url: Preauthenticated direct read URL (e.g. S3 GET URL).
        storage_key: Cloud object storage destination key.
        expires_in_seconds: Validity TTL for presigned download link.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    download_url: str = Field(description="Direct presigned GET endpoint")
    expires_in_seconds: int = Field(description="Download URL validity in seconds")
    job_id: str = Field(description="Job identifier")
    storage_key: str = Field(description="Cloud storage object key")
