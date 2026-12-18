"""Domain models for asynchronous GitHub Actions callback delivery.

Notes/Architectural Intent:
    Defines immutable correlation metadata, durable outbox records, and
    delivery results for decoupling long-running Hexaqueue runs from GitHub
    Actions runner wall-clock limits (ADR-009).
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class CallbackKind(StrEnum):
    """Supported outbound GitHub completion callback mechanisms."""

    CHECK_RUN = "check_run"
    COMMIT_STATUS = "commit_status"
    REPOSITORY_DISPATCH = "repository_dispatch"


class GitHubCorrelationContext(BaseModel):
    """Correlation metadata linking a Hexaqueue run to a GitHub PR or commit.

    Args:
        repository: Target ``owner/repo`` slug.
        head_sha: 40-char commit SHA associated with the workflow run.
        gh_run_id: Originating GitHub Actions workflow run ID.
        pr_number: Optional pull request number for ``head_sha`` deduplication.
        callback_kind: Delivery mechanism (``check_run`` or ``repository_dispatch``).
        check_name: Check Run display name when ``callback_kind == 'check_run'``.
        check_run_id: External GitHub Check Run ID once created.
        details_url: Optional dashboard URL attached to the Check Run.

    Notes/Architectural Intent:
        Contains zero credentials or bearer tokens (ADR-007).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str = Field(
        min_length=3,
        pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$",
        description="GitHub owner/repo slug",
    )
    head_sha: str = Field(min_length=7, description="Commit SHA for Check Run/status")
    gh_run_id: str = Field(min_length=1, description="GitHub Actions run ID")
    pr_number: int | None = Field(
        default=None, ge=1, description="Optional PR number for deduplication"
    )
    callback_kind: CallbackKind = Field(
        default=CallbackKind.CHECK_RUN, description="Outbound callback mechanism"
    )
    check_name: str = Field(
        default="Hexaqueue Cloud CI", description="GitHub Check Run name"
    )
    check_run_id: str | None = Field(
        default=None, description="External GitHub Check Run ID"
    )
    details_url: str | None = Field(
        default=None, description="Optional dashboard details URL"
    )
    status_context: str | None = Field(
        default=None,
        description="Optional GitHub commit status context (e.g. 'ci-success')",
    )
    retry_epoch: int = Field(
        default=0,
        ge=0,
        description="Monotonic retry generation incremented on job/run rerun",
    )


class CallbackOutboxRecord(BaseModel):
    """Persistent outbox entry representing a pending or delivered GitHub callback.

    Args:
        idempotency_key: Deterministic key (``<run_id>:<terminal_status>``).
        run_id: Hexaqueue run identifier.
        correlation: GitHub PR/commit correlation metadata.
        terminal_status: Hexaqueue terminal outcome (``COMPLETED``, ``FAILED``, ``CANCELLED``).
        summary: Human-readable completion summary.
        attempts: Number of delivery attempts performed so far.
        next_retry_at: Earliest UTC timestamp for the next delivery attempt.
        delivered_at: UTC timestamp when delivery succeeded, or None.
        last_error: Sanitized error string from the most recent failed attempt.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    idempotency_key: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    correlation: GitHubCorrelationContext
    terminal_status: str = Field(min_length=1)
    summary: str = Field(default="")
    attempts: int = Field(default=0, ge=0)
    next_retry_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    delivered_at: datetime | None = Field(default=None)
    last_error: str | None = Field(default=None)


class CallbackDeliveryResult(BaseModel):
    """Outcome of a single outbound GitHub callback HTTP attempt.

    Args:
        delivered: Whether GitHub acknowledged the callback.
        status_code: HTTP status code returned by GitHub, if any.
        external_id: External resource ID (e.g. Check Run ID) if created/updated.
        error: Sanitized error description on failure.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    delivered: bool
    status_code: int | None = None
    external_id: str | None = None
    error: str | None = None


__all__ = [
    "CallbackDeliveryResult",
    "CallbackKind",
    "CallbackOutboxRecord",
    "GitHubCorrelationContext",
]
