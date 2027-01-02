"""SQLAlchemy (Oracle ADB / SQLite) durable adapter for boundary audit logging.

Notes/Architectural Intent:
    Replaces the ephemeral ``InMemoryBoundaryAuditLoggerAdapter`` default in
    ``hexaqueue_server`` with a durable ``boundary_audit_records`` table backed
    by Oracle Autonomous Database in OCI production or SQLite in local/test
    environments (#234). All synchronous SQLAlchemy I/O runs via
    ``asyncio.to_thread`` so the asyncio event loop stays responsive.
"""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime

from hexastack_core.adapters.logging import get_logger
from sqlalchemy import DateTime, Engine, Float, Index, Integer, String, desc, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.security import BoundaryAuditRecord
from hexaqueue_core.ports.security import BoundaryAuditLoggerPort
from hexaqueue_server.adapters.storage.settings import DatabaseClusterSettingsAdapter

__all__ = [
    "BoundaryAuditRecordModel",
    "create_boundary_audit_logger",
    "DatabaseBoundaryAuditLoggerAdapter",
]

audit_logger = get_logger("hexaqueue.audit")


class _AuditBase(DeclarativeBase):
    """Declarative base for the ``boundary_audit_records`` table."""


class BoundaryAuditRecordModel(_AuditBase):
    """SQLAlchemy ORM model for immutable ``boundary_audit_records`` rows."""

    __tablename__ = "boundary_audit_records"
    __table_args__ = (
        Index("ix_boundary_audit_timestamp", "timestamp_utc"),
        Index("ix_boundary_audit_action", "action"),
    )

    audit_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    timestamp_utc: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    authorization_verdict: Mapped[str] = mapped_column(String(32), nullable=False)
    caller_spiffe_id: Mapped[str | None] = mapped_column(String(512), nullable=True)
    client_ip: Mapped[str | None] = mapped_column(String(128), nullable=True)
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    payload_sha256: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_boundary: Mapped[str] = mapped_column(String(256), nullable=False)
    target_resource_id: Mapped[str] = mapped_column(String(256), nullable=False)


def _normalize_utc(dt: datetime) -> datetime:
    """Ensure datetime is timezone-aware in UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _row_to_record(row: BoundaryAuditRecordModel) -> BoundaryAuditRecord:
    """Convert an ORM row into an immutable ``BoundaryAuditRecord``."""
    return BoundaryAuditRecord(
        audit_id=row.audit_id,
        timestamp_utc=_normalize_utc(row.timestamp_utc),
        action=row.action,
        authorization_verdict=row.authorization_verdict,
        caller_spiffe_id=row.caller_spiffe_id,
        client_ip=row.client_ip,
        duration_ms=row.duration_ms,
        payload_sha256=row.payload_sha256,
        status_code=row.status_code,
        target_boundary=row.target_boundary,
        target_resource_id=row.target_resource_id,
    )


class DatabaseBoundaryAuditLoggerAdapter(BoundaryAuditLoggerPort):
    """Durable Oracle ADB / SQLite implementation of ``BoundaryAuditLoggerPort``.

    Notes/Architectural Intent:
        Persists immutable boundary traversal and state-mutation audit records
        so audit trails survive controller restarts and can be queried by
        ``Admin`` and read-only ``Auditor`` roles.
    """

    def __init__(
        self,
        database_url: str | None = None,
        engine: Engine | None = None,
        *,
        auto_create_schema: bool = True,
        emit_structured_log: bool = True,
    ) -> None:
        """Initialize the durable boundary audit logger adapter.

        Args:
            database_url: Optional SQLAlchemy database URL (defaults to
                ``sqlite:///:memory:``).
            engine: Optional pre-configured SQLAlchemy ``Engine``.
            auto_create_schema: Whether to create the table automatically.
            emit_structured_log: Whether to also emit SIEM JSON via structured logging.
        """
        self._engine = DatabaseClusterSettingsAdapter._resolve_engine(
            database_url, engine
        )
        self._session_factory = sessionmaker(bind=self._engine, expire_on_commit=False)
        self._schema_initialized = not auto_create_schema
        self._emit_structured_log = emit_structured_log
        self._lock = threading.Lock()

    @classmethod
    def from_env(
        cls,
        *,
        auto_create_schema: bool = True,
        emit_structured_log: bool = True,
    ) -> DatabaseBoundaryAuditLoggerAdapter:
        """Construct adapter sharing Oracle ADB / ``HEXAQUEUE_DATABASE_URL`` config.

        Args:
            auto_create_schema: Whether to create ``boundary_audit_records`` automatically.
            emit_structured_log: Whether to emit SIEM JSON to ``hexaqueue.audit``.

        Returns:
            Configured ``DatabaseBoundaryAuditLoggerAdapter``.

        Raises:
            HexaqueueError: If no database environment configuration is present.
        """
        settings_adapter = DatabaseClusterSettingsAdapter.from_env(
            auto_create_schema=False
        )
        return cls(
            engine=settings_adapter._engine,
            auto_create_schema=auto_create_schema,
            emit_structured_log=emit_structured_log,
        )

    def _ensure_schema_sync(self) -> None:
        """Create the ``boundary_audit_records`` table if not yet initialized."""
        if not self._schema_initialized:
            _AuditBase.metadata.create_all(self._engine)
            self._schema_initialized = True

    def _insert_sync(self, record: BoundaryAuditRecord) -> None:
        """Persist one audit record synchronously inside a worker thread."""
        with self._lock:
            self._ensure_schema_sync()
            with self._session_factory() as session, session.begin():
                row = BoundaryAuditRecordModel(
                    audit_id=record.audit_id,
                    timestamp_utc=_normalize_utc(record.timestamp_utc),
                    action=record.action,
                    authorization_verdict=record.authorization_verdict,
                    caller_spiffe_id=record.caller_spiffe_id,
                    client_ip=record.client_ip,
                    duration_ms=record.duration_ms,
                    payload_sha256=record.payload_sha256,
                    status_code=record.status_code,
                    target_boundary=record.target_boundary,
                    target_resource_id=record.target_resource_id,
                )
                session.merge(row)

    def _query_sync(
        self,
        *,
        limit: int = 100,
        action: str | None = None,
        verdict: str | None = None,
        target_boundary: str | None = None,
        actor: str | None = None,
    ) -> list[BoundaryAuditRecord]:
        """Query persisted audit records ordered newest-first, returned chronologically."""
        bounded_limit = max(1, min(limit, 1000))
        stmt = select(BoundaryAuditRecordModel)
        if action:
            stmt = stmt.where(BoundaryAuditRecordModel.action == action)
        if verdict:
            stmt = stmt.where(BoundaryAuditRecordModel.authorization_verdict == verdict)
        if target_boundary:
            stmt = stmt.where(
                BoundaryAuditRecordModel.target_boundary.contains(target_boundary)
            )
        if actor:
            stmt = stmt.where(BoundaryAuditRecordModel.caller_spiffe_id.contains(actor))
        stmt = stmt.order_by(desc(BoundaryAuditRecordModel.timestamp_utc)).limit(
            bounded_limit
        )
        with self._lock:
            self._ensure_schema_sync()
            with self._session_factory() as session:
                rows = list(session.scalars(stmt).all())
        rows.reverse()
        return [_row_to_record(row) for row in rows]

    async def log_access(self, record: BoundaryAuditRecord) -> None:
        """Persist an immutable boundary audit record and optionally emit SIEM JSON.

        Args:
            record: Immutable ``BoundaryAuditRecord`` instance.

        Returns:
            None.
        """
        await asyncio.to_thread(self._insert_sync, record)
        if self._emit_structured_log:
            audit_logger.info(record.to_siem_json())

    async def get_recent_records(self, limit: int = 100) -> list[BoundaryAuditRecord]:
        """Retrieve recent audit records ordered chronologically.

        Args:
            limit: Maximum number of records to return (clamped to 1..1000).

        Returns:
            List of ``BoundaryAuditRecord`` items ordered oldest-to-newest.
        """
        return await asyncio.to_thread(self._query_sync, limit=limit)

    async def query_records(
        self,
        *,
        limit: int = 100,
        action: str | None = None,
        verdict: str | None = None,
        target_boundary: str | None = None,
        actor: str | None = None,
    ) -> list[BoundaryAuditRecord]:
        """Search durable audit records by action, verdict, boundary, or actor.

        Args:
            limit: Maximum number of records to return (clamped to 1..1000).
            action: Optional exact action filter (e.g. ``job_cancelled``).
            verdict: Optional exact verdict filter (``ALLOWED`` or ``DENIED``).
            target_boundary: Optional substring filter on ``target_boundary``.
            actor: Optional substring filter on ``caller_spiffe_id``.

        Returns:
            Matching ``BoundaryAuditRecord`` entries ordered chronologically.
        """
        return await asyncio.to_thread(
            self._query_sync,
            limit=limit,
            action=action,
            verdict=verdict,
            target_boundary=target_boundary,
            actor=actor,
        )

    def close(self) -> None:
        """Dispose the underlying SQLAlchemy engine and connection pool."""
        self._engine.dispose()


def create_boundary_audit_logger(
    *,
    emit_structured_log: bool = True,
) -> DatabaseBoundaryAuditLoggerAdapter:
    """Create the default durable boundary audit logger from environment config.

    Args:
        emit_structured_log: Whether to also emit structured SIEM JSON logs.

    Returns:
        ``DatabaseBoundaryAuditLoggerAdapter`` backed by Oracle ADB /
        ``HEXAQUEUE_DATABASE_URL`` when configured, or in-memory SQLite otherwise.

    Notes/Architectural Intent:
        Keeps zero filesystem side effects in unconfigured/test environments
        while sharing the exact durable SQLAlchemy schema across all runtimes.
    """
    try:
        return DatabaseBoundaryAuditLoggerAdapter.from_env(
            emit_structured_log=emit_structured_log
        )
    except HexaqueueError:
        return DatabaseBoundaryAuditLoggerAdapter(
            emit_structured_log=emit_structured_log
        )
