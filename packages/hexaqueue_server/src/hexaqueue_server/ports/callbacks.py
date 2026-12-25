"""Abstract port contracts for durable GitHub callback outbox and delivery.

Notes/Architectural Intent:
    Separates restart-safe outbox persistence (``CallbackOutboxPort``) from
    outbound GitHub REST transport (``GitHubCallbackPort``) per ADR-001 and ADR-009.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from hexastack_core.ports.composite import single_adapter_only

from hexaqueue_server.domain.callbacks import (
    CallbackDeliveryResult,
    CallbackOutboxRecord,
    GitHubCorrelationContext,
)


@single_adapter_only
class CallbackOutboxPort(ABC):
    """Persistent outbox and PR correlation registry for async CI callbacks."""

    @abstractmethod
    async def register_correlation(
        self, run_id: str, correlation: GitHubCorrelationContext
    ) -> None:
        """Persist GitHub correlation metadata for ``run_id``.

        Args:
            run_id: Hexaqueue run identifier.
            correlation: GitHub PR/commit correlation metadata.
        """

    @abstractmethod
    async def get_correlation(self, run_id: str) -> GitHubCorrelationContext | None:
        """Fetch stored GitHub correlation metadata for ``run_id``, if any.

        Args:
            run_id: Hexaqueue run identifier.

        Returns:
            Stored ``GitHubCorrelationContext`` or ``None``.
        """

    @abstractmethod
    async def find_superseded_runs(
        self, repository: str, pr_number: int, current_head_sha: str
    ) -> list[str]:
        """Return earlier active ``run_id`` entries for the same PR with an older SHA.

        Args:
            repository: GitHub ``owner/repo`` slug.
            pr_number: Pull request number.
            current_head_sha: Newly submitted commit SHA.

        Returns:
            List of superseded Hexaqueue ``run_id`` strings.
        """

    @abstractmethod
    async def mark_run_superseded(self, run_id: str) -> None:
        """Mark ``run_id`` as superseded so it is not returned again.

        Args:
            run_id: Superseded Hexaqueue run identifier.
        """

    @abstractmethod
    async def enqueue_callback(
        self, record: CallbackOutboxRecord
    ) -> CallbackOutboxRecord:
        """Idempotently persist an outbound callback record.

        Args:
            record: Callback record keyed by ``idempotency_key``.

        Returns:
            The persisted ``CallbackOutboxRecord`` (existing if duplicate key).
        """

    @abstractmethod
    async def list_pending(self, *, now: datetime) -> list[CallbackOutboxRecord]:
        """Return undelivered outbox records whose ``next_retry_at <= now``.

        Args:
            now: Reference UTC timestamp.

        Returns:
            List of due ``CallbackOutboxRecord`` entries.
        """

    @abstractmethod
    async def mark_delivered(
        self, idempotency_key: str, *, delivered_at: datetime
    ) -> None:
        """Mark an outbox record as successfully delivered.

        Args:
            idempotency_key: Deterministic callback key.
            delivered_at: UTC delivery timestamp.
        """

    @abstractmethod
    async def mark_retry_failed(
        self,
        idempotency_key: str,
        *,
        attempts: int,
        next_retry_at: datetime,
        last_error: str,
    ) -> None:
        """Record a failed delivery attempt and schedule the next retry.

        Args:
            idempotency_key: Deterministic callback key.
            attempts: Updated attempt count.
            next_retry_at: Next eligible UTC retry timestamp.
            last_error: Sanitized error description.
        """


class GitHubCallbackPort(ABC):
    """Outbound GitHub API adapter for Check Runs and ``repository_dispatch``."""

    @abstractmethod
    async def create_check_run_in_progress(
        self, run_id: str, correlation: GitHubCorrelationContext
    ) -> CallbackDeliveryResult:
        """Create an ``in_progress`` GitHub Check Run for ``head_sha``.

        Args:
            run_id: Hexaqueue run identifier (stored as ``external_id`` on GitHub).
            correlation: GitHub correlation context.

        Returns:
            ``CallbackDeliveryResult`` containing ``external_id`` (Check Run ID).
        """

    @abstractmethod
    async def complete_check_run(
        self, record: CallbackOutboxRecord
    ) -> CallbackDeliveryResult:
        """Complete an existing Check Run (or create completed if ID absent).

        Args:
            record: Outbox record with ``terminal_status`` and ``summary``.

        Returns:
            ``CallbackDeliveryResult`` indicating delivery status.
        """

    @abstractmethod
    async def set_commit_status(
        self,
        run_id: str,
        correlation: GitHubCorrelationContext,
        *,
        state: str,
        description: str = "",
    ) -> CallbackDeliveryResult:
        """Create or update a GitHub Commit Status for ``head_sha``.

        Args:
            run_id: Hexaqueue run identifier.
            correlation: GitHub correlation context.
            state: Commit status state (``pending``, ``success``, ``failure``, ``error``).
            description: Short human-readable status description.

        Returns:
            ``CallbackDeliveryResult`` indicating delivery status.
        """

    @abstractmethod
    async def emit_repository_dispatch(
        self, record: CallbackOutboxRecord
    ) -> CallbackDeliveryResult:
        """Emit ``POST /repos/{owner}/{repo}/dispatches`` for two-phase CI.

        Args:
            record: Outbox record with ``terminal_status`` and correlation metadata.

        Returns:
            ``CallbackDeliveryResult`` indicating delivery status.
        """


__all__ = [
    "CallbackOutboxPort",
    "GitHubCallbackPort",
]
