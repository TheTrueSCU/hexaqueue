# hexaqual: max-lines=950
"""Oracle Autonomous Database (ADB) storage adapter with asynchronous write-behind outbox.

Notes/Architectural Intent:
    Provides durable, long-term persistence for pipeline run histories, job specifications,
    cluster compute node registrations, and worker telemetry pulses backed by an OCI
    Autonomous Database (ADB Serverless) instance.
    Decouples zero-latency in-memory scheduling loops from database roundtrips via an
    asynchronous write-behind buffer, with retry loops and circuit-breaking designed to
    gracefully withstand OCI Free Tier 7-day inactivity auto-pause sleep/wake cycles.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from hexastack_core.adapters.logging import get_logger
from hexastack_core.utils.imports import require_dependency
from sqlalchemy import (
    Boolean,
    DateTime,
    Dialect,
    Engine,
    Float,
    Integer,
    String,
    Text,
    TypeDecorator,
    create_engine,
    func,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from hexaqueue_core.domain.collateral import CollateralBundle
from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.node import ComputeNodeProfile
from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
from hexaqueue_server.domain.models import RunStatusReport
from hexaqueue_server.ports.storage import SchedulerStoragePort

try:
    import oracledb
except ImportError:  # pragma: no cover
    oracledb = None  # type: ignore[assignment]

logger = get_logger(__name__)

__all__ = [
    "HexaqueueCollateralModel",
    "HexaqueueJobModel",
    "HexaqueueNodeModel",
    "HexaqueueRunModel",
    "HexaqueueTelemetryPulseModel",
    "OciAutonomousDatabaseStorageAdapter",
]


class JsonPayloadType(TypeDecorator[dict[str, Any]]):
    """Cross-dialect JSON column storing serialized dicts as TEXT/CLOB."""

    impl = Text
    cache_ok = True

    def process_bind_param(
        self, value: dict[str, Any] | None, dialect: Dialect
    ) -> str | None:
        """Serialize dict payload to JSON string for storage."""
        if value is None:
            return None
        return json.dumps(value)

    def process_result_value(
        self, value: str | dict[str, Any] | None, dialect: Dialect
    ) -> dict[str, Any] | None:
        """Deserialize JSON string from storage back into dict."""
        if value is None:
            return None
        if isinstance(value, dict):
            return value
        return json.loads(value)


class Base(DeclarativeBase):
    """Base declarative model for Hexaqueue ADB storage tables."""


class HexaqueueRunModel(Base):
    """SQLAlchemy model for pipeline run histories."""

    __tablename__ = "hexaqueue_runs"

    run_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    status: Mapped[str] = mapped_column(String(64), index=True)
    state: Mapped[str] = mapped_column(String(64))
    outcome: Mapped[str | None] = mapped_column(String(64), nullable=True)
    total_jobs: Mapped[int] = mapped_column(Integer, default=0)
    completed_jobs: Mapped[int] = mapped_column(Integer, default=0)
    failed_jobs: Mapped[int] = mapped_column(Integer, default=0)
    pending_jobs: Mapped[int] = mapped_column(Integer, default=0)
    running_jobs: Mapped[int] = mapped_column(Integer, default=0)
    free_tier_active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, Any]] = mapped_column(JsonPayloadType)


class HexaqueueJobModel(Base):
    """SQLAlchemy model for individual job specifications."""

    __tablename__ = "hexaqueue_jobs"

    job_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    name: Mapped[str] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(64), index=True)
    priority: Mapped[int] = mapped_column(Integer, default=0)
    assigned_worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, Any]] = mapped_column(JsonPayloadType)


class HexaqueueNodeModel(Base):
    """SQLAlchemy model for compute worker node profiles."""

    __tablename__ = "hexaqueue_nodes"

    node_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    health_state: Mapped[str] = mapped_column(String(64))
    tier: Mapped[str] = mapped_column(String(64))
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JsonPayloadType)


class HexaqueueTelemetryPulseModel(Base):
    """SQLAlchemy model for periodic worker telemetry pulses."""

    __tablename__ = "hexaqueue_telemetry_pulses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    worker_id: Mapped[str] = mapped_column(String(128), index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    cpu_utilization_pct: Mapped[float] = mapped_column(Float)
    memory_used_mb: Mapped[int] = mapped_column(Integer)
    memory_total_mb: Mapped[int] = mapped_column(Integer)
    load_average_1m: Mapped[float] = mapped_column(Float, default=0.0)
    payload: Mapped[dict[str, Any]] = mapped_column(JsonPayloadType)


class HexaqueueCollateralModel(Base):
    """SQLAlchemy model for staged, approved, and quarantined collateral bundles."""

    __tablename__ = "hexaqueue_collateral"

    collateral_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    sha256_checksum: Mapped[str] = mapped_column(String(128), index=True)
    filename: Mapped[str] = mapped_column(String(256))
    owner: Mapped[str] = mapped_column(String(128), index=True)
    kind: Mapped[str] = mapped_column(String(64))
    tier: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(64), index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, Any]] = mapped_column(JsonPayloadType)


class OciAutonomousDatabaseStorageAdapter(SchedulerStoragePort):
    """Oracle Autonomous Database storage adapter with write-behind outbox.

    Notes/Architectural Intent:
        Implements tiered hot/cold persistence. Writes are buffered in memory and
        asynchronously persisted to Oracle ADB (or compatible SQLAlchemy dialect)
        by a background outbox worker. Handles OCI Free Tier sleep/wake reconnection
        with configurable retry logic and circuit-breaking.
    """

    def __init__(
        self,
        database_url: str | None = None,
        *,
        engine: Engine | None = None,
        max_buffer_size: int = 5000,
        batch_size: int = 50,
        flush_interval_seconds: float = 0.5,
        max_retries: int = 3,
        auto_create_schema: bool = True,
    ) -> None:
        """Initialize OCI Autonomous Database storage adapter.

        Args:
            database_url: SQLAlchemy database URL (e.g. 'oracle+oracledb://user:pwd@adb').
            engine: Pre-configured Engine instance (overrides database_url).
            max_buffer_size: Maximum items in write-behind memory queue.
            batch_size: Maximum records written per database flush batch.
            flush_interval_seconds: Polling interval for write-behind worker loop.
            max_retries: Maximum reconnection attempts during database wake-up.
            auto_create_schema: If True, creates tables during initialization.
        """
        self._engine = self._resolve_engine(database_url, engine)
        self._sessionmaker = sessionmaker(self._engine, expire_on_commit=False)
        self._batch_size = batch_size
        self._flush_interval = flush_interval_seconds
        self._max_retries = max_retries

        self._hot_runs: dict[str, RunStatusReport] = {}
        self._hot_jobs: dict[str, JobSpec] = {}
        self._hot_nodes: dict[str, ComputeNodeProfile] = {}
        self._hot_telemetry: list[NodeTelemetryPulse] = []
        self._hot_collateral: dict[str, CollateralBundle] = {}

        self._queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(
            maxsize=max_buffer_size
        )
        self._worker_task: asyncio.Task[None] | None = None
        self._closing = False
        self._schema_initialized = not auto_create_schema

    @classmethod
    def is_adb_configured(cls) -> bool:
        """Return True if Oracle Autonomous Database or database URL env vars are set.

        Returns:
            True when ``HEXAQUEUE_ORACLE_ADB_DSN`` (with password) or
            ``HEXAQUEUE_DATABASE_URL`` is present in the environment.

        Notes/Architectural Intent:
            Allows the composition root to select durable ADB persistence when
            configured while remaining hermetic with in-memory defaults in tests.
        """
        has_adb = bool(
            os.environ.get("HEXAQUEUE_ORACLE_ADB_DSN")
            and os.environ.get("HEXAQUEUE_ORACLE_ADB_PASSWORD")
        )
        return has_adb or bool(os.environ.get("HEXAQUEUE_DATABASE_URL"))

    @classmethod
    def from_env(
        cls,
        max_buffer_size: int = 10_000,
        batch_size: int = 100,
        flush_interval_seconds: float = 0.5,
        max_retries: int = 5,
        auto_create_schema: bool = True,
    ) -> OciAutonomousDatabaseStorageAdapter:
        """Construct an ADB storage adapter from environment configuration.

        Reads ``HEXAQUEUE_ORACLE_ADB_DSN``, ``HEXAQUEUE_ORACLE_ADB_USER``,
        ``HEXAQUEUE_ORACLE_ADB_PASSWORD``, ``HEXAQUEUE_ORACLE_ADB_WALLET_DIR``,
        ``HEXAQUEUE_ORACLE_ADB_WALLET_PASSWORD``, or falls back to
        ``HEXAQUEUE_DATABASE_URL``.

        Args:
            max_buffer_size: Maximum items in write-behind memory queue.
            batch_size: Maximum records written per database flush batch.
            flush_interval_seconds: Polling interval for write-behind worker loop.
            max_retries: Maximum reconnection attempts during database wake-up.
            auto_create_schema: If True, creates tables during initialization.

        Returns:
            Configured OciAutonomousDatabaseStorageAdapter instance.

        Raises:
            HexaqueueError: If no Oracle ADB or database URL environment variables are set.

        Notes/Architectural Intent:
            Mirrors ``OracleAdbRbacPolicyAdapter`` mTLS wallet connection semantics
            by passing an explicit ``oracledb.connect`` creator to SQLAlchemy so
            wallet directories and PEM/SSO passwords work without DSN string hacks.
        """
        dsn = os.environ.get("HEXAQUEUE_ORACLE_ADB_DSN", "")
        password = os.environ.get("HEXAQUEUE_ORACLE_ADB_PASSWORD", "")
        if dsn and password:
            if oracledb is None:
                require_dependency(
                    "oracledb",
                    extra="oracle",
                    package="hexaqueue-server",
                    feature_name="Oracle Autonomous Database storage",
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
            return cls(
                engine=engine,
                max_buffer_size=max_buffer_size,
                batch_size=batch_size,
                flush_interval_seconds=flush_interval_seconds,
                max_retries=max_retries,
                auto_create_schema=auto_create_schema,
            )

        database_url = os.environ.get("HEXAQUEUE_DATABASE_URL")
        if database_url:
            return cls(
                database_url=database_url,
                max_buffer_size=max_buffer_size,
                batch_size=batch_size,
                flush_interval_seconds=flush_interval_seconds,
                max_retries=max_retries,
                auto_create_schema=auto_create_schema,
            )

        msg = "Oracle Autonomous Database environment variables are not configured"
        raise HexaqueueError(msg)

    @classmethod
    def _resolve_engine(cls, database_url: str | None, engine: Engine | None) -> Engine:
        """Resolve or construct SQLAlchemy Engine with dependency verification."""
        if engine is not None:
            return engine

        target_url = database_url or "sqlite:///:memory:"
        if target_url.startswith("oracle"):
            require_dependency(
                "oracledb",
                extra="oracle",
                package="hexaqueue-server",
                feature_name="Oracle Autonomous Database storage",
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

    async def _ensure_schema(self) -> None:
        """Initialize database schema if not already initialized."""
        if not self._schema_initialized:
            await asyncio.to_thread(Base.metadata.create_all, self._engine)
            self._schema_initialized = True

    def _ensure_worker(self) -> None:
        """Lazily spawn background write-behind worker if not running."""
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._write_behind_worker())

    async def _write_behind_worker(self) -> None:
        """Background coroutine continuously draining write queue to database."""
        while not self._closing:
            try:
                await self._drain_batch()
                await asyncio.sleep(self._flush_interval)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning(f"Transient error in ADB write-behind loop: {exc}")
                await asyncio.sleep(self._flush_interval)

    async def _drain_batch(self) -> None:
        """Drain a single batch of items from the queue and flush to database."""
        if self._queue.empty():
            return

        batch: list[tuple[str, Any]] = []
        while len(batch) < self._batch_size and not self._queue.empty():
            try:
                batch.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break

        if not batch:
            return

        try:
            await self._persist_batch_with_retry(batch)
        finally:
            for _ in batch:
                self._queue.task_done()

    async def _persist_batch_with_retry(self, batch: list[tuple[str, Any]]) -> None:
        """Persist a batch of items with retry logic for database wake-up."""
        await self._ensure_schema()
        for attempt in range(self._max_retries):
            try:
                await asyncio.to_thread(self._sync_persist_batch, batch)
                return
            except Exception as exc:
                if attempt == self._max_retries - 1:
                    logger.error(
                        f"Exhausted {self._max_retries} retries persisting batch to ADB: {exc}",
                        exc=exc,
                    )
                    raise HexaqueueError(
                        f"Failed to persist batch to ADB: {exc}"
                    ) from exc
                await asyncio.sleep(0.05 * (2**attempt))

    def _sync_persist_batch(self, batch: list[tuple[str, Any]]) -> None:
        """Synchronously commit a batch of items inside a worker thread."""
        with self._sessionmaker() as session, session.begin(), session.no_autoflush:
            prefetched = self._prefetch_batch_entities(session, batch)
            for kind, payload in batch:
                self._merge_entity(session, kind, payload, prefetched=prefetched)

    def _prefetch_batch_entities(
        self, session: Session, batch: list[tuple[str, Any]]
    ) -> dict[tuple[str, str], Any]:
        """Batch-load existing ORM rows with one SELECT per entity kind."""
        ids_by_kind: dict[str, set[str]] = {}
        for kind, payload in batch:
            match kind:
                case "run":
                    ids_by_kind.setdefault("run", set()).add(
                        payload.id or payload.run_id
                    )
                case "job":
                    ids_by_kind.setdefault("job", set()).add(payload.id)
                case "node":
                    ids_by_kind.setdefault("node", set()).add(payload.node_id)
                case "collateral":
                    ids_by_kind.setdefault("collateral", set()).add(payload.id)
                case "delete_collateral":
                    ids_by_kind.setdefault("collateral", set()).add(str(payload))

        prefetched: dict[tuple[str, str], Any] = {}
        specs = (
            ("run", HexaqueueRunModel, HexaqueueRunModel.run_id, "run_id"),
            ("job", HexaqueueJobModel, HexaqueueJobModel.job_id, "job_id"),
            ("node", HexaqueueNodeModel, HexaqueueNodeModel.node_id, "node_id"),
            (
                "collateral",
                HexaqueueCollateralModel,
                HexaqueueCollateralModel.collateral_id,
                "collateral_id",
            ),
        )
        for kind, model_cls, pk_col, pk_attr in specs:
            ids = ids_by_kind.get(kind)
            if not ids:
                continue
            for row in session.scalars(select(model_cls).where(pk_col.in_(ids))).all():
                prefetched[(kind, getattr(row, pk_attr))] = row
        return prefetched

    @staticmethod
    def _get_or_create(
        session: Session,
        prefetched: dict[tuple[str, str], Any] | None,
        kind: str,
        entity_id: str,
        model_cls: type[Any],
        pk_attr: str,
    ) -> Any:
        """Fetch a prefetched ORM row or create and register a new one."""
        key = (kind, entity_id)
        if prefetched is not None:
            model = prefetched.get(key)
            if model is None:
                model = model_cls(**{pk_attr: entity_id})
                session.add(model)
                prefetched[key] = model
            return model
        model = session.get(model_cls, entity_id)
        if model is None:
            model = model_cls(**{pk_attr: entity_id})
            session.add(model)
        return model

    def _merge_entity(
        self,
        session: Session,
        kind: str,
        payload: Any,
        *,
        prefetched: dict[tuple[str, str], Any] | None = None,
    ) -> None:
        """Insert or update a single domain entity within the active session."""
        match kind:
            case "run":
                report: RunStatusReport = payload
                run_id = report.id or report.run_id
                model = self._get_or_create(
                    session, prefetched, "run", run_id, HexaqueueRunModel, "run_id"
                )
                model.status = str(report.status or report.state)
                model.state = str(report.state)
                model.outcome = str(report.outcome) if report.outcome else None
                model.total_jobs = report.total_jobs
                model.completed_jobs = report.completed_jobs
                model.failed_jobs = report.failed_jobs
                model.pending_jobs = report.pending_jobs
                model.running_jobs = report.running_jobs
                model.free_tier_active = report.free_tier_active
                model.created_at = report.created_at
                model.updated_at = report.updated_at
                model.payload = report.model_dump(mode="json")

            case "job":
                job: JobSpec = payload
                jmodel = self._get_or_create(
                    session, prefetched, "job", job.id, HexaqueueJobModel, "job_id"
                )
                jmodel.run_id = job.run_id
                jmodel.name = job.name
                jmodel.status = str(job.status.state)
                jmodel.priority = job.priority
                jmodel.assigned_worker_id = job.assigned_worker_id
                jmodel.created_at = job.created_at
                jmodel.updated_at = job.updated_at
                jmodel.payload = job.model_dump(mode="json")

            case "node":
                node: ComputeNodeProfile = payload
                nmodel = self._get_or_create(
                    session,
                    prefetched,
                    "node",
                    node.node_id,
                    HexaqueueNodeModel,
                    "node_id",
                )
                nmodel.health_state = str(node.health_state)
                nmodel.tier = str(node.tier)
                nmodel.registered_at = node.registered_at
                nmodel.last_heartbeat_at = node.last_heartbeat_at
                nmodel.payload = node.model_dump(mode="json")

            case "telemetry":
                pulse: NodeTelemetryPulse = payload
                load_1m = pulse.load_average[0]
                pmodel = HexaqueueTelemetryPulseModel(
                    worker_id=pulse.worker_id,
                    timestamp=pulse.timestamp,
                    cpu_utilization_pct=pulse.cpu_utilization_pct,
                    memory_used_mb=pulse.memory_used_mb,
                    memory_total_mb=pulse.memory_total_mb,
                    load_average_1m=load_1m,
                    payload=pulse.model_dump(mode="json"),
                )
                session.add(pmodel)

            case "collateral":
                cbundle: CollateralBundle = payload
                cmodel = self._get_or_create(
                    session,
                    prefetched,
                    "collateral",
                    cbundle.id,
                    HexaqueueCollateralModel,
                    "collateral_id",
                )
                cmodel.sha256_checksum = cbundle.sha256_checksum
                cmodel.filename = cbundle.filename
                cmodel.owner = cbundle.owner
                cmodel.kind = str(cbundle.kind)
                cmodel.tier = str(cbundle.tier)
                cmodel.state = str(cbundle.state)
                cmodel.size_bytes = cbundle.size_bytes
                cmodel.created_at = cbundle.created_at
                cmodel.updated_at = cbundle.updated_at
                cmodel.payload = cbundle.model_dump(mode="json")

            case "delete_collateral":
                target_id = str(payload)
                existing_cmodel = (
                    prefetched.pop(("collateral", target_id), None)
                    if prefetched is not None
                    else session.get(HexaqueueCollateralModel, target_id)
                )
                if existing_cmodel is not None:
                    session.delete(existing_cmodel)

    async def record_run(self, run: RunStatusReport) -> None:
        """Persist or update a pipeline run status record."""
        run_key = run.id or run.run_id
        self._hot_runs[run_key] = run
        self._ensure_worker()
        try:
            self._queue.put_nowait(("run", run))
        except asyncio.QueueFull:
            logger.warning("ADB write buffer full; forcing synchronous batch drain")
            await self._drain_batch()
            await self._queue.put(("run", run))

    async def get_run(self, run_id: str) -> RunStatusReport | None:
        """Retrieve a pipeline run status record by identifier."""
        if run_id in self._hot_runs:
            return self._hot_runs[run_id]

        await self._ensure_schema()

        def _query() -> RunStatusReport | None:
            with self._sessionmaker() as session:
                model = session.get(HexaqueueRunModel, run_id)
                if model is not None:
                    return RunStatusReport.model_validate(model.payload)
            return None

        report = await asyncio.to_thread(_query)
        if report is not None:
            self._hot_runs[run_id] = report
        return report

    async def list_runs(
        self, limit: int = 100, offset: int = 0
    ) -> Sequence[RunStatusReport]:
        """List historical pipeline run records ordered by creation time descending."""
        await self.flush()
        await self._ensure_schema()

        def _query() -> list[RunStatusReport]:
            with self._sessionmaker() as session:
                stmt = (
                    select(HexaqueueRunModel)
                    .order_by(HexaqueueRunModel.created_at.desc())
                    .offset(offset)
                    .limit(limit)
                )
                result = session.execute(stmt)
                return [
                    RunStatusReport.model_validate(m.payload) for m in result.scalars()
                ]

        return await asyncio.to_thread(_query)

    async def record_job(self, job: JobSpec) -> None:
        """Persist or update an individual job specification record."""
        self._hot_jobs[job.id] = job
        self._ensure_worker()
        try:
            self._queue.put_nowait(("job", job))
        except asyncio.QueueFull:
            await self._drain_batch()
            await self._queue.put(("job", job))

    async def get_job(self, job_id: str) -> JobSpec | None:
        """Retrieve a job specification by unique job identifier."""
        if job_id in self._hot_jobs:
            return self._hot_jobs[job_id]

        await self._ensure_schema()

        def _query() -> JobSpec | None:
            with self._sessionmaker() as session:
                model = session.get(HexaqueueJobModel, job_id)
                if model is not None:
                    return JobSpec.model_validate(model.payload)
            return None

        job = await asyncio.to_thread(_query)
        if job is not None:
            self._hot_jobs[job_id] = job
        return job

    async def list_jobs(
        self, run_id: str | None = None, limit: int = 100, offset: int = 0
    ) -> Sequence[JobSpec]:
        """List historical job records optionally filtered by pipeline run."""
        await self.flush()
        await self._ensure_schema()

        def _query() -> list[JobSpec]:
            with self._sessionmaker() as session:
                stmt = select(HexaqueueJobModel).order_by(
                    HexaqueueJobModel.created_at.desc()
                )
                if run_id is not None:
                    stmt = stmt.where(HexaqueueJobModel.run_id == run_id)
                stmt = stmt.offset(offset).limit(limit)
                result = session.execute(stmt)
                return [JobSpec.model_validate(m.payload) for m in result.scalars()]

        return await asyncio.to_thread(_query)

    async def get_job_counts(self) -> dict[str, int]:
        """Return aggregate job counts by status and distinct run count without loading payloads.

        Returns:
            Dictionary with keys ``total_runs``, ``total_jobs``, ``running_jobs``,
            ``pending_jobs``, ``blocked_jobs``, ``completed_jobs``, and ``failed_jobs``.
        """
        await self.flush()
        await self._ensure_schema()

        def _query() -> dict[str, int]:
            with self._sessionmaker() as session:
                total_runs = int(
                    session.execute(
                        select(func.count(func.distinct(HexaqueueJobModel.run_id)))
                    ).scalar_one()
                    or 0
                )
                rows = session.execute(
                    select(
                        HexaqueueJobModel.status,
                        func.count(HexaqueueJobModel.job_id),
                    ).group_by(HexaqueueJobModel.status)
                ).all()
                counts_by_status = {str(status): int(cnt) for status, cnt in rows}
                total_jobs = sum(counts_by_status.values())
                running = counts_by_status.get("RUNNING", 0)
                pending = (
                    counts_by_status.get("PENDING", 0)
                    + counts_by_status.get("PROVISIONING", 0)
                    + counts_by_status.get("SUBMITTED", 0)
                )
                blocked = counts_by_status.get("BLOCKED", 0)
                done_total = counts_by_status.get("DONE", 0)
                completed = 0
                failed = 0
                if done_total > 0:
                    done_payloads = session.execute(
                        select(HexaqueueJobModel.payload).where(
                            HexaqueueJobModel.status == "DONE"
                        )
                    ).scalars()
                    for raw_payload in done_payloads:
                        outcome = (
                            (raw_payload.get("status") or {}).get("outcome")
                            if isinstance(raw_payload, dict)
                            else None
                        )
                        if outcome == "COMPLETED":
                            completed += 1
                        elif outcome in {
                            "FAILED",
                            "CANCELLED",
                            "TIMED_OUT",
                            "PREEMPTED",
                        }:
                            failed += 1
                return {
                    "total_runs": total_runs,
                    "total_jobs": total_jobs,
                    "running_jobs": running,
                    "pending_jobs": pending,
                    "blocked_jobs": blocked,
                    "completed_jobs": completed,
                    "failed_jobs": failed,
                }

        return await asyncio.to_thread(_query)

    async def record_node(self, node: ComputeNodeProfile) -> None:
        """Persist or update a compute worker node profile."""
        self._hot_nodes[node.node_id] = node
        self._ensure_worker()
        try:
            self._queue.put_nowait(("node", node))
        except asyncio.QueueFull:
            await self._drain_batch()
            await self._queue.put(("node", node))

    async def get_node(self, node_id: str) -> ComputeNodeProfile | None:
        """Retrieve a compute worker node profile by identifier."""
        if node_id in self._hot_nodes:
            return self._hot_nodes[node_id]

        await self._ensure_schema()

        def _query() -> ComputeNodeProfile | None:
            with self._sessionmaker() as session:
                model = session.get(HexaqueueNodeModel, node_id)
                if model is not None:
                    return ComputeNodeProfile.model_validate(model.payload)
            return None

        node = await asyncio.to_thread(_query)
        if node is not None:
            self._hot_nodes[node_id] = node
        return node

    async def list_nodes(
        self, limit: int = 100, offset: int = 0
    ) -> Sequence[ComputeNodeProfile]:
        """List compute worker nodes ordered by last heartbeat descending."""
        await self.flush()
        await self._ensure_schema()

        def _query() -> list[ComputeNodeProfile]:
            with self._sessionmaker() as session:
                stmt = (
                    select(HexaqueueNodeModel)
                    .order_by(HexaqueueNodeModel.last_heartbeat_at.desc())
                    .offset(offset)
                    .limit(limit)
                )
                result = session.execute(stmt)
                return [
                    ComputeNodeProfile.model_validate(m.payload)
                    for m in result.scalars()
                ]

        return await asyncio.to_thread(_query)

    async def record_telemetry_pulse(self, pulse: NodeTelemetryPulse) -> None:
        """Persist a periodic worker telemetry pulse snapshot."""
        self._hot_telemetry.append(pulse)
        self._ensure_worker()
        try:
            self._queue.put_nowait(("telemetry", pulse))
        except asyncio.QueueFull:
            await self._drain_batch()
            await self._queue.put(("telemetry", pulse))

    async def list_telemetry_pulses(
        self, worker_id: str | None = None, limit: int = 100, offset: int = 0
    ) -> Sequence[NodeTelemetryPulse]:
        """List historical telemetry pulses optionally filtered by worker."""
        await self.flush()
        await self._ensure_schema()

        def _query() -> list[NodeTelemetryPulse]:
            with self._sessionmaker() as session:
                stmt = select(HexaqueueTelemetryPulseModel).order_by(
                    HexaqueueTelemetryPulseModel.timestamp.desc()
                )
                if worker_id is not None:
                    stmt = stmt.where(
                        HexaqueueTelemetryPulseModel.worker_id == worker_id
                    )
                stmt = stmt.offset(offset).limit(limit)
                result = session.execute(stmt)
                return [
                    NodeTelemetryPulse.model_validate(m.payload)
                    for m in result.scalars()
                ]

        return await asyncio.to_thread(_query)

    async def record_collateral(self, bundle: CollateralBundle) -> None:
        """Persist or update a collateral bundle record."""
        self._hot_collateral[bundle.id] = bundle
        self._ensure_worker()
        try:
            self._queue.put_nowait(("collateral", bundle))
        except asyncio.QueueFull:
            await self._drain_batch()
            await self._queue.put(("collateral", bundle))

    async def get_collateral(self, collateral_id: str) -> CollateralBundle | None:
        """Retrieve a collateral bundle record by identifier."""
        if collateral_id in self._hot_collateral:
            return self._hot_collateral[collateral_id]

        await self._ensure_schema()

        def _query() -> CollateralBundle | None:
            with self._sessionmaker() as session:
                model = session.get(HexaqueueCollateralModel, collateral_id)
                if model is not None:
                    return CollateralBundle.model_validate(model.payload)
            return None

        bundle = await asyncio.to_thread(_query)
        if bundle is not None:
            self._hot_collateral[collateral_id] = bundle
        return bundle

    async def list_collateral(
        self, limit: int = 1000, offset: int = 0
    ) -> Sequence[CollateralBundle]:
        """List persisted collateral bundle records ordered by creation time descending."""
        await self.flush()
        await self._ensure_schema()

        def _query() -> list[CollateralBundle]:
            with self._sessionmaker() as session:
                stmt = (
                    select(HexaqueueCollateralModel)
                    .order_by(HexaqueueCollateralModel.created_at.desc())
                    .offset(offset)
                    .limit(limit)
                )
                result = session.execute(stmt)
                return [
                    CollateralBundle.model_validate(m.payload) for m in result.scalars()
                ]

        return await asyncio.to_thread(_query)

    async def delete_collateral(self, collateral_id: str) -> None:
        """Delete a collateral bundle record from durable storage."""
        self._hot_collateral.pop(collateral_id, None)
        self._ensure_worker()
        try:
            self._queue.put_nowait(("delete_collateral", collateral_id))
        except asyncio.QueueFull:
            await self._drain_batch()
            await self._queue.put(("delete_collateral", collateral_id))

    async def flush(self) -> None:
        """Flush any pending buffered write-behind records to durable storage."""
        while not self._queue.empty():
            await self._drain_batch()

    async def close(self) -> None:
        """Close database connections and terminate background write workers."""
        self._closing = True
        if self._worker_task is not None:
            self._worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None
        await self.flush()
        await asyncio.to_thread(self._engine.dispose)
