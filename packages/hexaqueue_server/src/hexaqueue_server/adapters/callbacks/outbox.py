"""SQLite-backed durable callback outbox and PR correlation registry.

Notes/Architectural Intent:
    Persists GitHub correlation metadata and outbound callback records in SQLite
    so pending Check Run or ``repository_dispatch`` notifications survive
    controller restarts (ADR-009). Stores zero credentials (ADR-007).
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path

from hexaqueue_server.domain.callbacks import (
    CallbackOutboxRecord,
    GitHubCorrelationContext,
)
from hexaqueue_server.ports.callbacks import CallbackOutboxPort


class SqliteCallbackOutboxAdapter(CallbackOutboxPort):
    """Durable SQLite implementation of ``CallbackOutboxPort``."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        """Initialize the SQLite callback outbox store.

        Args:
            db_path: SQLite database file path or ``':memory:'``.
        """
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._lock = asyncio.Lock()
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS github_correlations (
                    run_id TEXT PRIMARY KEY,
                    repository TEXT NOT NULL,
                    head_sha TEXT NOT NULL,
                    pr_number INTEGER,
                    superseded INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS callback_outbox (
                    idempotency_key TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    terminal_status TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    correlation_json TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_retry_at TEXT NOT NULL,
                    delivered_at TEXT,
                    last_error TEXT
                )
                """
            )

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()

    async def register_correlation(
        self, run_id: str, correlation: GitHubCorrelationContext
    ) -> None:
        """Persist GitHub correlation metadata for ``run_id``."""
        async with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO github_correlations (
                        run_id, repository, head_sha, pr_number, superseded, payload_json
                    ) VALUES (?, ?, ?, ?, 0, ?)
                    ON CONFLICT(run_id) DO UPDATE SET
                        repository = excluded.repository,
                        head_sha = excluded.head_sha,
                        pr_number = excluded.pr_number,
                        payload_json = excluded.payload_json
                    """,
                    (
                        run_id,
                        correlation.repository,
                        correlation.head_sha,
                        correlation.pr_number,
                        correlation.model_dump_json(),
                    ),
                )

    async def get_correlation(self, run_id: str) -> GitHubCorrelationContext | None:
        """Fetch stored GitHub correlation metadata for ``run_id``, if any."""
        async with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM github_correlations WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return GitHubCorrelationContext.model_validate_json(row[0])

    async def find_superseded_runs(
        self, repository: str, pr_number: int, current_head_sha: str
    ) -> list[str]:
        """Return earlier active ``run_id`` entries for the same PR with an older SHA."""
        async with self._lock:
            rows = self._conn.execute(
                """
                SELECT run_id FROM github_correlations
                WHERE repository = ?
                  AND pr_number = ?
                  AND head_sha != ?
                  AND superseded = 0
                """,
                (repository, pr_number, current_head_sha),
            ).fetchall()
        return [str(r[0]) for r in rows]

    async def mark_run_superseded(self, run_id: str) -> None:
        """Mark ``run_id`` as superseded."""
        async with self._lock:
            with self._conn:
                self._conn.execute(
                    "UPDATE github_correlations SET superseded = 1 WHERE run_id = ?",
                    (run_id,),
                )

    async def enqueue_callback(
        self, record: CallbackOutboxRecord
    ) -> CallbackOutboxRecord:
        """Idempotently persist an outbound callback record."""
        async with self._lock:
            existing = self._conn.execute(
                """
                SELECT idempotency_key, run_id, terminal_status, summary,
                       correlation_json, attempts, next_retry_at, delivered_at, last_error
                FROM callback_outbox
                WHERE idempotency_key = ?
                """,
                (record.idempotency_key,),
            ).fetchone()
            if existing is not None:
                return self._row_to_record(existing)

            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO callback_outbox (
                        idempotency_key, run_id, terminal_status, summary,
                        correlation_json, attempts, next_retry_at, delivered_at, last_error
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.idempotency_key,
                        record.run_id,
                        record.terminal_status,
                        record.summary,
                        record.correlation.model_dump_json(),
                        record.attempts,
                        record.next_retry_at.isoformat(),
                        record.delivered_at.isoformat()
                        if record.delivered_at is not None
                        else None,
                        record.last_error,
                    ),
                )
        return record

    async def list_pending(self, *, now: datetime) -> list[CallbackOutboxRecord]:
        """Return undelivered outbox records whose ``next_retry_at <= now``."""
        async with self._lock:
            rows = self._conn.execute(
                """
                SELECT idempotency_key, run_id, terminal_status, summary,
                       correlation_json, attempts, next_retry_at, delivered_at, last_error
                FROM callback_outbox
                WHERE delivered_at IS NULL
                ORDER BY next_retry_at ASC
                """
            ).fetchall()
        due: list[CallbackOutboxRecord] = []
        for row in rows:
            rec = self._row_to_record(row)
            if rec.next_retry_at <= now:
                due.append(rec)
        return due

    async def mark_delivered(
        self, idempotency_key: str, *, delivered_at: datetime
    ) -> None:
        """Mark an outbox record as successfully delivered."""
        async with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE callback_outbox
                    SET delivered_at = ?, last_error = NULL
                    WHERE idempotency_key = ?
                    """,
                    (delivered_at.isoformat(), idempotency_key),
                )

    async def mark_retry_failed(
        self,
        idempotency_key: str,
        *,
        attempts: int,
        next_retry_at: datetime,
        last_error: str,
    ) -> None:
        """Record a failed delivery attempt and schedule the next retry."""
        async with self._lock:
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE callback_outbox
                    SET attempts = ?, next_retry_at = ?, last_error = ?
                    WHERE idempotency_key = ?
                    """,
                    (attempts, next_retry_at.isoformat(), last_error, idempotency_key),
                )

    @staticmethod
    def _row_to_record(row: tuple[object, ...]) -> CallbackOutboxRecord:
        return CallbackOutboxRecord(
            idempotency_key=str(row[0]),
            run_id=str(row[1]),
            terminal_status=str(row[2]),
            summary=str(row[3]),
            correlation=GitHubCorrelationContext.model_validate_json(str(row[4])),
            attempts=int(str(row[5])),
            next_retry_at=datetime.fromisoformat(str(row[6])),
            delivered_at=(
                datetime.fromisoformat(str(row[7])) if row[7] is not None else None
            ),
            last_error=str(row[8]) if row[8] is not None else None,
        )


__all__ = ["SqliteCallbackOutboxAdapter"]
