"""SQLAlchemy (Oracle ADB / SQLite) adapter for durable cluster settings.

Notes/Architectural Intent:
    Persists runtime control-plane overrides in the ``cluster_settings``
    table across Oracle Autonomous Database (OCI production) and SQLite
    (local/testing). Stores ``key``, ``value_json``, ``source``,
    ``config_hash``, ``updated_at``, and ``updated_by`` with synchronous
    SQLAlchemy sessions dispatched via ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from typing import Any

from hexastack_core.utils.imports import require_dependency
from sqlalchemy import DateTime, Engine, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.settings import ClusterSettingRecord, SettingSource
from hexaqueue_core.ports.settings import ClusterSettingsPort

try:
    import oracledb
except ImportError:  # pragma: no cover
    oracledb = None  # type: ignore[assignment]

__all__ = [
    "ClusterSettingModel",
    "DatabaseClusterSettingsAdapter",
]


class _SettingsBase(DeclarativeBase):
    """Declarative base for the ``cluster_settings`` table."""


class ClusterSettingModel(_SettingsBase):
    """SQLAlchemy ORM model for the ``cluster_settings`` table."""

    __tablename__ = "cluster_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="persisted")
    config_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    updated_by: Mapped[str] = mapped_column(
        String(128), nullable=False, default="system"
    )


def _normalize_utc(dt: datetime) -> datetime:
    """Ensure datetime is timezone-aware in UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class DatabaseClusterSettingsAdapter(ClusterSettingsPort):
    """Oracle ADB / SQLite implementation of ``ClusterSettingsPort``.

    Args:
        database_url: Optional SQLAlchemy database URL (defaults to
            ``sqlite:///:memory:``).
        engine: Optional pre-configured SQLAlchemy ``Engine``.
        auto_create_schema: Whether to run ``create_all`` on first access.
    """

    def __init__(
        self,
        database_url: str | None = None,
        engine: Engine | None = None,
        auto_create_schema: bool = True,
    ) -> None:
        """Initialize the database cluster settings adapter."""
        self._engine = self._resolve_engine(database_url, engine)
        self._session_factory = sessionmaker(bind=self._engine, expire_on_commit=False)
        self._schema_initialized = not auto_create_schema

    @classmethod
    def _resolve_engine(cls, database_url: str | None, engine: Engine | None) -> Engine:
        """Resolve or construct a SQLAlchemy Engine."""
        if engine is not None:
            return engine
        target_url = database_url or "sqlite:///:memory:"
        if target_url.startswith("oracle"):
            require_dependency(
                "oracledb",
                extra="oracle",
                package="hexaqueue-server",
                feature_name="Oracle Autonomous Database cluster settings",
            )
            return create_engine(target_url, pool_pre_ping=True, echo=False)
        if target_url == "sqlite:///:memory:":
            return create_engine(
                target_url,
                connect_args={"check_same_thread": False},
                poolclass=StaticPool,
                echo=False,
            )
        return create_engine(target_url, echo=False)

    @classmethod
    def from_env(
        cls, auto_create_schema: bool = True
    ) -> DatabaseClusterSettingsAdapter:
        """Construct adapter from Oracle ADB or ``HEXAQUEUE_DATABASE_URL`` env vars.

        Args:
            auto_create_schema: Whether to create ``cluster_settings`` table automatically.

        Returns:
            Configured ``DatabaseClusterSettingsAdapter``.

        Raises:
            HexaqueueError: If no database environment configuration is present.
        """
        dsn = os.environ.get("HEXAQUEUE_ORACLE_ADB_DSN", "")
        password = os.environ.get("HEXAQUEUE_ORACLE_ADB_PASSWORD", "")
        if dsn and password:
            if oracledb is None:
                require_dependency(
                    "oracledb",
                    extra="oracle",
                    package="hexaqueue-server",
                    feature_name="Oracle Autonomous Database cluster settings",
                )
                msg = "oracledb is required for Oracle Autonomous Database storage"
                raise HexaqueueError(msg)

            user = os.environ.get("HEXAQUEUE_ORACLE_ADB_USER", "ADMIN")
            wallet_dir = os.environ.get("HEXAQUEUE_ORACLE_ADB_WALLET_DIR")
            wallet_password = os.environ.get("HEXAQUEUE_ORACLE_ADB_WALLET_PASSWORD")
            oracledb_mod = oracledb

            def _connect() -> Any:
                kwargs: dict[str, Any] = {
                    "user": user,
                    "password": password,
                    "dsn": dsn,
                }
                if wallet_dir:
                    kwargs["config_dir"] = wallet_dir
                    kwargs["wallet_location"] = wallet_dir
                    if wallet_password:
                        kwargs["wallet_password"] = wallet_password
                if oracledb_mod is None:
                    msg = "oracledb is required for Oracle Autonomous Database storage"
                    raise HexaqueueError(msg)
                return oracledb_mod.connect(**kwargs)

            engine = create_engine(
                "oracle+oracledb://",
                creator=_connect,
                pool_pre_ping=True,
                echo=False,
            )
            return cls(engine=engine, auto_create_schema=auto_create_schema)

        database_url = os.environ.get("HEXAQUEUE_DATABASE_URL")
        if database_url:
            return cls(database_url=database_url, auto_create_schema=auto_create_schema)

        msg = "Oracle Autonomous Database or HEXAQUEUE_DATABASE_URL is not configured"
        raise HexaqueueError(msg)

    def _ensure_schema_sync(self) -> None:
        """Create ``cluster_settings`` table if not yet initialized."""
        if not self._schema_initialized:
            _SettingsBase.metadata.create_all(self._engine)
            self._schema_initialized = True

    @staticmethod
    def _row_to_record(row: ClusterSettingModel) -> ClusterSettingRecord:
        """Convert ORM row to domain ``ClusterSettingRecord``."""
        return ClusterSettingRecord(
            namespace=row.key,
            values=json.loads(row.value_json),
            source=SettingSource(row.source),
            config_hash=row.config_hash,
            updated_at=_normalize_utc(row.updated_at),
            updated_by=row.updated_by,
        )

    def _get_sync(self, namespace: str) -> ClusterSettingRecord | None:
        self._ensure_schema_sync()
        with Session(self._engine) as session:
            row = session.get(ClusterSettingModel, namespace)
            return self._row_to_record(row) if row is not None else None

    def _put_sync(self, record: ClusterSettingRecord) -> ClusterSettingRecord:
        self._ensure_schema_sync()
        payload = json.dumps(record.values, sort_keys=True)
        with Session(self._engine) as session:
            row = session.get(ClusterSettingModel, record.namespace)
            if row is None:
                row = ClusterSettingModel(
                    key=record.namespace,
                    value_json=payload,
                    source=record.source.value,
                    config_hash=record.config_hash,
                    updated_at=_normalize_utc(record.updated_at),
                    updated_by=record.updated_by,
                )
                session.add(row)
            else:
                row.value_json = payload
                row.source = record.source.value
                row.config_hash = record.config_hash
                row.updated_at = _normalize_utc(record.updated_at)
                row.updated_by = record.updated_by
            session.commit()
        return record

    def _delete_sync(self, namespace: str) -> bool:
        self._ensure_schema_sync()
        with Session(self._engine) as session:
            row = session.get(ClusterSettingModel, namespace)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    def _list_sync(self) -> list[ClusterSettingRecord]:
        self._ensure_schema_sync()
        with Session(self._engine) as session:
            stmt = select(ClusterSettingModel).order_by(ClusterSettingModel.key)
            rows = session.scalars(stmt).all()
            return [self._row_to_record(row) for row in rows]

    async def get_record(self, namespace: str) -> ClusterSettingRecord | None:
        """Fetch persisted override record for ``namespace`` from database."""
        return await asyncio.to_thread(self._get_sync, namespace)

    async def put_record(self, record: ClusterSettingRecord) -> ClusterSettingRecord:
        """Persist or update ``record`` in the ``cluster_settings`` table."""
        return await asyncio.to_thread(self._put_sync, record)

    async def delete_record(self, namespace: str) -> bool:
        """Delete persisted override for ``namespace`` from database."""
        return await asyncio.to_thread(self._delete_sync, namespace)

    async def list_records(self) -> list[ClusterSettingRecord]:
        """List all persisted records from ``cluster_settings`` ordered by key."""
        return await asyncio.to_thread(self._list_sync)

    def close(self) -> None:
        """Dispose the underlying SQLAlchemy engine and connection pool."""
        self._engine.dispose()
