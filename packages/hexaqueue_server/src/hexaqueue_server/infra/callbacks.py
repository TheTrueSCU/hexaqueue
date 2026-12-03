"""Orchestrator for async GitHub Actions Check Run / dispatch callbacks.

Notes/Architectural Intent:
    Coordinates PR ``head_sha`` deduplication (cancelling superseded runs),
    ``in_progress`` Check Run creation, and durable outbox retry delivery
    across controller restarts (ADR-009).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hexaqueue_server.domain.callbacks import (
    CallbackDeliveryResult,
    CallbackKind,
    CallbackOutboxRecord,
    GitHubCorrelationContext,
)
from hexaqueue_server.ports.callbacks import CallbackOutboxPort, GitHubCallbackPort
from hexaqueue_server.ports.controller import SchedulerControllerPort


class GitHubCallbackDispatcher:
    """High-level coordinator for async GitHub CI callbacks and PR dedup."""

    def __init__(
        self,
        outbox: CallbackOutboxPort,
        github_client: GitHubCallbackPort,
        *,
        max_backoff_seconds: int = 300,
    ) -> None:
        """Initialize the callback dispatcher.

        Args:
            outbox: Persistent ``CallbackOutboxPort`` implementation.
            github_client: Outbound ``GitHubCallbackPort`` implementation.
            max_backoff_seconds: Ceiling for exponential retry backoff.
        """
        self._outbox = outbox
        self._github = github_client
        self._max_backoff_seconds = max(1, max_backoff_seconds)

    async def on_run_submitted(
        self,
        run_id: str,
        correlation: GitHubCorrelationContext,
        *,
        controller: SchedulerControllerPort | None = None,
    ) -> list[str]:
        """Register PR correlation, cancel superseded runs, and open Check Run.

        Args:
            run_id: Newly submitted Hexaqueue run identifier.
            correlation: GitHub PR/commit correlation metadata.
            controller: Optional controller used to cancel superseded runs.

        Returns:
            List of superseded ``run_id`` strings that were marked/cancelled.
        """
        superseded: list[str] = []
        if correlation.pr_number is not None:
            superseded = await self._outbox.find_superseded_runs(
                correlation.repository,
                correlation.pr_number,
                correlation.head_sha,
            )
            for old_run_id in superseded:
                if controller is not None:
                    await controller.cancel_run(old_run_id)
                await self._outbox.mark_run_superseded(old_run_id)

        updated_corr = correlation
        if correlation.callback_kind is CallbackKind.CHECK_RUN:
            res = await self._github.create_check_run_in_progress(run_id, correlation)
            if res.delivered and res.external_id:
                updated_corr = correlation.model_copy(
                    update={"check_run_id": res.external_id}
                )

        await self._outbox.register_correlation(run_id, updated_corr)
        return superseded

    async def on_run_completed(
        self,
        run_id: str,
        terminal_status: str,
        *,
        summary: str = "",
        now: datetime | None = None,
    ) -> CallbackDeliveryResult | None:
        """Enqueue a durable completion callback and attempt immediate delivery.

        Args:
            run_id: Completed Hexaqueue run identifier.
            terminal_status: Terminal outcome (``COMPLETED``, ``FAILED``, ``CANCELLED``).
            summary: Optional completion summary.
            now: Optional UTC reference timestamp.

        Returns:
            ``CallbackDeliveryResult`` if correlation existed, else ``None``.
        """
        correlation = await self._outbox.get_correlation(run_id)
        if correlation is None:
            return None

        ref_now = now or datetime.now(UTC)
        record = CallbackOutboxRecord(
            idempotency_key=f"{run_id}:{terminal_status.upper()}",
            run_id=run_id,
            correlation=correlation,
            terminal_status=terminal_status.upper(),
            summary=summary,
            next_retry_at=ref_now,
        )
        persisted = await self._outbox.enqueue_callback(record)
        if persisted.delivered_at is not None:
            return CallbackDeliveryResult(delivered=True, status_code=200)
        return await self._deliver_record(persisted, now=ref_now)

    async def flush_pending(self, *, now: datetime | None = None) -> int:
        """Attempt delivery for all due pending outbox records.

        Args:
            now: Optional UTC reference timestamp.

        Returns:
            Count of records successfully delivered in this sweep.
        """
        ref_now = now or datetime.now(UTC)
        due_records = await self._outbox.list_pending(now=ref_now)
        delivered_count = 0
        for rec in due_records:
            res = await self._deliver_record(rec, now=ref_now)
            if res.delivered:
                delivered_count += 1
        return delivered_count

    async def _deliver_record(
        self, record: CallbackOutboxRecord, *, now: datetime
    ) -> CallbackDeliveryResult:
        if record.correlation.callback_kind is CallbackKind.REPOSITORY_DISPATCH:
            res = await self._github.emit_repository_dispatch(record)
        else:
            res = await self._github.complete_check_run(record)

        if res.delivered:
            await self._outbox.mark_delivered(record.idempotency_key, delivered_at=now)
            return res

        next_attempts = record.attempts + 1
        backoff = min(self._max_backoff_seconds, 2**next_attempts)
        await self._outbox.mark_retry_failed(
            record.idempotency_key,
            attempts=next_attempts,
            next_retry_at=now + timedelta(seconds=backoff),
            last_error=res.error or "Unknown callback delivery failure",
        )
        return res


__all__ = ["GitHubCallbackDispatcher"]
