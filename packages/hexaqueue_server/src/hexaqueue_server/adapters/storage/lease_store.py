"""In-memory and SQLAlchemy (Oracle ADB / SQLite) lease coordinator stores.

Notes/Architectural Intent:
    Persists ``SliceLeaseCoordinator`` worker registrations, active leases, and
    pending tasks across controller restarts using three focused tables:
    ``hexaqueue_lease_workers``, ``hexaqueue_active_leases``, and
    ``hexaqueue_pending_tasks``. Works identically on Oracle Autonomous Database
    and SQLite via synchronous SQLAlchemy sessions dispatched with
    ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import DateTime, Engine, String, Text, delete, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from hexaqueue_core.domain.lease import (
    SliceLease,
    SliceTaskDescriptor,
    WorkerRegistration,
)
from hexaqueue_server.ports.lease_store import LeaseCoordinatorStorePort

__all__ = [
    "DatabaseLeaseCoordinatorStoreAdapter",
    "HexaqueueActiveLeaseModel",
    "HexaqueueLeaseWorkerModel",
    "HexaqueuePendingTaskModel",
    "InMemoryLeaseCoordinatorStoreAdapter",
]


def _ensure_utc(value: datetime) -> datetime:
    """Normalize naive timestamps loaded from SQLite back to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class _LeaseStoreBase(DeclarativeBase):
    """Declarative base for lease coordinator persistence tables."""


class HexaqueueLeaseWorkerModel(_LeaseStoreBase):
    """SQLAlchemy ORM model for persisted ``WorkerRegistration`` records."""

    __tablename__ = "hexaqueue_lease_workers"

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True
    )
    payload: Mapped[str] = mapped_column(Text)


class HexaqueueActiveLeaseModel(_LeaseStoreBase):
    """SQLAlchemy ORM model for persisted active ``SliceLease`` contracts."""

    __tablename__ = "hexaqueue_active_leases"

    lease_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    worker_id: Mapped[str] = mapped_column(String(128), index=True)
    slice_id: Mapped[str] = mapped_column(String(256), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    payload: Mapped[str] = mapped_column(Text)


class HexaqueuePendingTaskModel(_LeaseStoreBase):
    """SQLAlchemy ORM model for persisted pending ``SliceTaskDescriptor`` items."""

    __tablename__ = "hexaqueue_pending_tasks"

    slice_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(256), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    payload: Mapped[str] = mapped_column(Text)


class InMemoryLeaseCoordinatorStoreAdapter(LeaseCoordinatorStorePort):
    """In-memory ``LeaseCoordinatorStorePort`` double for hermetic unit tests."""

    def __init__(self) -> None:
        self._workers: dict[str, tuple[WorkerRegistration, datetime]] = {}
        self._active_leases: dict[str, SliceLease] = {}
        self._pending_tasks: dict[str, SliceTaskDescriptor] = {}

    async def save_worker(self, reg: WorkerRegistration, last_seen: datetime) -> None:
        """Store worker registration and last-seen timestamp in memory."""
        self._workers[reg.worker_id] = (reg, _ensure_utc(last_seen))

    async def delete_worker(self, worker_id: str) -> None:
        """Delete worker registration from memory."""
        self._workers.pop(worker_id, None)

    async def load_workers(self) -> Sequence[tuple[WorkerRegistration, datetime]]:
        """Return all stored worker registrations."""
        return list(self._workers.values())

    async def save_active_lease(self, lease: SliceLease) -> None:
        """Store active lease in memory."""
        self._active_leases[lease.lease_id] = lease

    async def delete_active_lease(self, lease_id: str) -> None:
        """Delete active lease from memory."""
        self._active_leases.pop(lease_id, None)

    async def load_active_leases(self) -> Sequence[SliceLease]:
        """Return all stored active leases."""
        return list(self._active_leases.values())

    async def save_pending_task(self, task: SliceTaskDescriptor) -> None:
        """Store pending task descriptor in memory."""
        self._pending_tasks[task.slice_id] = task

    async def delete_pending_task(self, slice_id: str) -> None:
        """Delete pending task descriptor from memory."""
        self._pending_tasks.pop(slice_id, None)

    async def load_pending_tasks(self) -> Sequence[SliceTaskDescriptor]:
        """Return all stored pending tasks ordered by creation timestamp."""
        return sorted(self._pending_tasks.values(), key=lambda t: t.created_at)


class DatabaseLeaseCoordinatorStoreAdapter(LeaseCoordinatorStorePort):
    """SQLAlchemy-backed ``LeaseCoordinatorStorePort`` for Oracle ADB and SQLite.

    Args:
        engine: Pre-configured SQLAlchemy ``Engine`` instance.
        auto_create_schema: If True, create coordinator tables on initialization.
    """

    def __init__(
        self,
        engine: Engine,
        *,
        auto_create_schema: bool = True,
    ) -> None:
        self._engine = engine
        self._session_factory: sessionmaker[Session] = sessionmaker(
            bind=self._engine, expire_on_commit=False
        )
        if auto_create_schema:
            _LeaseStoreBase.metadata.create_all(self._engine)

    def _save_worker_sync(self, reg: WorkerRegistration, last_seen: datetime) -> None:
        payload_json = json.dumps(reg.model_dump(mode="json"))
        ts = _ensure_utc(last_seen)
        with self._session_factory() as session:
            existing = session.get(HexaqueueLeaseWorkerModel, reg.worker_id)
            if existing is None:
                session.add(
                    HexaqueueLeaseWorkerModel(
                        worker_id=reg.worker_id,
                        last_heartbeat_at=ts,
                        payload=payload_json,
                    )
                )
            else:
                existing.last_heartbeat_at = ts
                existing.payload = payload_json
            session.commit()

    def _delete_worker_sync(self, worker_id: str) -> None:
        with self._session_factory() as session:
            session.execute(
                delete(HexaqueueLeaseWorkerModel).where(
                    HexaqueueLeaseWorkerModel.worker_id == worker_id
                )
            )
            session.commit()

    def _load_workers_sync(self) -> list[tuple[WorkerRegistration, datetime]]:
        with self._session_factory() as session:
            rows = session.execute(select(HexaqueueLeaseWorkerModel)).scalars().all()
            return [
                (
                    WorkerRegistration.model_validate_json(row.payload),
                    _ensure_utc(row.last_heartbeat_at),
                )
                for row in rows
            ]

    def _save_active_lease_sync(self, lease: SliceLease) -> None:
        payload_json = json.dumps(lease.model_dump(mode="json"))
        expires = _ensure_utc(lease.expires_at)
        with self._session_factory() as session:
            existing = session.get(HexaqueueActiveLeaseModel, lease.lease_id)
            if existing is None:
                session.add(
                    HexaqueueActiveLeaseModel(
                        lease_id=lease.lease_id,
                        worker_id=lease.worker_id,
                        slice_id=lease.task.slice_id,
                        expires_at=expires,
                        payload=payload_json,
                    )
                )
            else:
                existing.worker_id = lease.worker_id
                existing.slice_id = lease.task.slice_id
                existing.expires_at = expires
                existing.payload = payload_json
            session.commit()

    def _delete_active_lease_sync(self, lease_id: str) -> None:
        with self._session_factory() as session:
            session.execute(
                delete(HexaqueueActiveLeaseModel).where(
                    HexaqueueActiveLeaseModel.lease_id == lease_id
                )
            )
            session.commit()

    def _load_active_leases_sync(self) -> list[SliceLease]:
        with self._session_factory() as session:
            rows = session.execute(select(HexaqueueActiveLeaseModel)).scalars().all()
            return [SliceLease.model_validate_json(row.payload) for row in rows]

    def _save_pending_task_sync(self, task: SliceTaskDescriptor) -> None:
        payload_json = json.dumps(task.model_dump(mode="json"))
        created = _ensure_utc(task.created_at)
        with self._session_factory() as session:
            existing = session.get(HexaqueuePendingTaskModel, task.slice_id)
            if existing is None:
                session.add(
                    HexaqueuePendingTaskModel(
                        slice_id=task.slice_id,
                        session_id=task.session_id,
                        created_at=created,
                        payload=payload_json,
                    )
                )
            else:
                existing.session_id = task.session_id
                existing.created_at = created
                existing.payload = payload_json
            session.commit()

    def _delete_pending_task_sync(self, slice_id: str) -> None:
        with self._session_factory() as session:
            session.execute(
                delete(HexaqueuePendingTaskModel).where(
                    HexaqueuePendingTaskModel.slice_id == slice_id
                )
            )
            session.commit()

    def _load_pending_tasks_sync(self) -> list[SliceTaskDescriptor]:
        with self._session_factory() as session:
            stmt = select(HexaqueuePendingTaskModel).order_by(
                HexaqueuePendingTaskModel.created_at.asc()
            )
            rows = session.execute(stmt).scalars().all()
            return [
                SliceTaskDescriptor.model_validate_json(row.payload) for row in rows
            ]

    async def save_worker(self, reg: WorkerRegistration, last_seen: datetime) -> None:
        """Persist or update a worker registration in SQL storage."""
        await asyncio.to_thread(self._save_worker_sync, reg, last_seen)

    async def delete_worker(self, worker_id: str) -> None:
        """Delete a worker registration from SQL storage."""
        await asyncio.to_thread(self._delete_worker_sync, worker_id)

    async def load_workers(self) -> Sequence[tuple[WorkerRegistration, datetime]]:
        """Load persisted worker registrations from SQL storage."""
        return await asyncio.to_thread(self._load_workers_sync)

    async def save_active_lease(self, lease: SliceLease) -> None:
        """Persist or update an active lease in SQL storage."""
        await asyncio.to_thread(self._save_active_lease_sync, lease)

    async def delete_active_lease(self, lease_id: str) -> None:
        """Delete an active lease from SQL storage."""
        await asyncio.to_thread(self._delete_active_lease_sync, lease_id)

    async def load_active_leases(self) -> Sequence[SliceLease]:
        """Load persisted active leases from SQL storage."""
        return await asyncio.to_thread(self._load_active_leases_sync)

    async def save_pending_task(self, task: SliceTaskDescriptor) -> None:
        """Persist or update a pending task in SQL storage."""
        await asyncio.to_thread(self._save_pending_task_sync, task)

    async def delete_pending_task(self, slice_id: str) -> None:
        """Delete a pending task from SQL storage."""
        await asyncio.to_thread(self._delete_pending_task_sync, slice_id)

    async def load_pending_tasks(self) -> Sequence[SliceTaskDescriptor]:
        """Load persisted pending tasks ordered by creation timestamp."""
        return await asyncio.to_thread(self._load_pending_tasks_sync)

    def close(self) -> None:
        """Dispose the underlying SQLAlchemy engine and connection pool."""
        self._engine.dispose()
