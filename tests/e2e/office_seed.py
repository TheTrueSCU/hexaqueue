"""Demo 'office' seed data and async multi-worker pool helpers for E2E/demo tests.

Notes/Architectural Intent:
    Models a generic software engineering company with ``frontend`` and ``backend``
    teams, seven RBAC personas (``alice``–``grace``), realistic historical runs
    and collateral, and a lightweight in-process ``AsyncWorkerPool`` that runs
    multiple ``WorkerAgent`` loops concurrently without needing containers or VMs.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import TracebackType

from hexastack_auth.adapters.password import Pbkdf2PasswordHasher

from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralKind,
    CollateralState,
    CollateralTier,
)
from hexaqueue_core.domain.job import JobLifecycleEvent, JobSpec
from hexaqueue_core.domain.lifecycle import (
    JobState,
    JobStatus,
    RunOutcome,
    RunState,
    TerminalOutcome,
)
from hexaqueue_core.domain.rbac import TeamMembership, TeamSpec
from hexaqueue_server.adapters.rbac_store import SqliteRbacPolicyAdapter
from hexaqueue_server.adapters.storage.oracle import (
    OciAutonomousDatabaseStorageAdapter,
)
from hexaqueue_server.domain.models import RunStatusReport
from hexaqueue_server.domain.rbac import RbacPrincipal
from hexaqueue_worker.adapters.agent import WorkerAgent, WorkerAgentConfig

OFFICE_PASSWORD = "office-demo-pass"


@dataclass(frozen=True)
class OfficePersona:
    """Represents a seeded user in the demo office organization."""

    principal_id: str
    display_name: str
    description: str
    roles: frozenset[str]
    team_memberships: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class OfficeWorkerSpec:
    """Static definition for a simulated office worker node."""

    worker_id: str
    hostname: str
    trust_tier: str
    ocpus: int = 2
    memory_mb: int = 4096
    owner_id: str | None = None
    team_id: str | None = None
    labels: dict[str, str] = field(default_factory=dict)


OFFICE_TEAMS: tuple[TeamSpec, ...] = (
    TeamSpec(
        team_id="frontend",
        name="Frontend Engineering",
        description="Web UI, design system, and client build pipelines.",
    ),
    TeamSpec(
        team_id="backend",
        name="Backend Engineering",
        description="APIs, data services, and distributed workers.",
    ),
)

OFFICE_PERSONAS: tuple[OfficePersona, ...] = (
    OfficePersona(
        principal_id="alice",
        display_name="Alice",
        description="software engineering manager",
        roles=frozenset({"user"}),
        team_memberships={"frontend": "lead", "backend": "lead"},
    ),
    OfficePersona(
        principal_id="bob",
        display_name="Bob",
        description="IT / platform admin",
        roles=frozenset({"admin"}),
    ),
    OfficePersona(
        principal_id="carol",
        display_name="Carol",
        description="PM / finance liaison",
        roles=frozenset({"finops"}),
    ),
    OfficePersona(
        principal_id="dave",
        display_name="Dave",
        description="frontend team lead",
        roles=frozenset({"user"}),
        team_memberships={"frontend": "lead"},
    ),
    OfficePersona(
        principal_id="eve",
        display_name="Eve",
        description="backend team lead",
        roles=frozenset({"user"}),
        team_memberships={"backend": "lead"},
    ),
    OfficePersona(
        principal_id="frank",
        display_name="Frank",
        description="frontend engineer",
        roles=frozenset({"user"}),
        team_memberships={"frontend": "member"},
    ),
    OfficePersona(
        principal_id="grace",
        display_name="Grace",
        description="backend engineer",
        roles=frozenset({"user"}),
        team_memberships={"backend": "member"},
    ),
)

OFFICE_WORKERS: dict[str, OfficeWorkerSpec] = {
    "frank-laptop": OfficeWorkerSpec(
        worker_id="frank-laptop",
        hostname="frank-laptop.local",
        trust_tier="PERSONAL",
        ocpus=2,
        memory_mb=4096,
        owner_id="frank",
        labels={"pool": "laptop", "persona": "frank"},
    ),
    "grace-laptop": OfficeWorkerSpec(
        worker_id="grace-laptop",
        hostname="grace-laptop.local",
        trust_tier="PERSONAL",
        ocpus=2,
        memory_mb=4096,
        owner_id="grace",
        labels={"pool": "laptop", "persona": "grace"},
    ),
    "fe-pool-01": OfficeWorkerSpec(
        worker_id="fe-pool-01",
        hostname="fe-pool-01.office.local",
        trust_tier="TEAM",
        ocpus=4,
        memory_mb=8192,
        team_id="frontend",
        labels={"pool": "team", "team": "frontend"},
    ),
    "be-pool-01": OfficeWorkerSpec(
        worker_id="be-pool-01",
        hostname="be-pool-01.office.local",
        trust_tier="TEAM",
        ocpus=4,
        memory_mb=8192,
        team_id="backend",
        labels={"pool": "team", "team": "backend"},
    ),
    "cloud-shared-01": OfficeWorkerSpec(
        worker_id="cloud-shared-01",
        hostname="cloud-shared-01.office.local",
        trust_tier="SHARED",
        ocpus=8,
        memory_mb=16384,
        labels={"pool": "shared"},
    ),
}


def _seed_office_rbac(db_path: Path, now_iso: str) -> None:
    """Seed office teams, memberships, and RBAC principals into SQLite."""
    hasher = Pbkdf2PasswordHasher()
    password_hash = hasher.hash_password(OFFICE_PASSWORD)
    rbac = SqliteRbacPolicyAdapter(db_path=db_path)
    try:
        for team in OFFICE_TEAMS:
            rbac.create_team(
                TeamSpec(
                    team_id=team.team_id,
                    name=team.name,
                    description=team.description,
                    created_at=now_iso,
                )
            )
        for persona in OFFICE_PERSONAS:
            rbac.upsert_principal(
                RbacPrincipal(
                    principal_id=persona.principal_id,
                    hashed_secret=password_hash,
                    roles=persona.roles,
                    is_active=True,
                )
            )
            for team_id, role in persona.team_memberships.items():
                membership_role: str = role
                rbac.upsert_team_membership(
                    TeamMembership(
                        team_id=team_id,
                        principal_id=persona.principal_id,
                        role="lead" if membership_role == "lead" else "member",
                        created_at=now_iso,
                    )
                )
    finally:
        rbac._conn.close()


def _build_office_history(
    now: datetime,
) -> tuple[list[RunStatusReport], list[JobSpec], list[CollateralBundle]]:
    """Build relative-timestamped runs, jobs, and collateral for the office seed."""
    t_50 = now - timedelta(minutes=50)
    t_42 = now - timedelta(minutes=42)
    t_35 = now - timedelta(minutes=35)
    t_28 = now - timedelta(minutes=28)
    t_20 = now - timedelta(minutes=20)
    t_12 = now - timedelta(minutes=12)
    t_06 = now - timedelta(minutes=6)

    runs = [
        RunStatusReport(
            run_id="office-fe-run-1",
            id="office-fe-run-1",
            name="fe-design-system-build",
            state=RunState.DONE,
            outcome=RunOutcome.SUCCEEDED,
            total_jobs=2,
            completed_jobs=2,
            failed_jobs=0,
            running_jobs=0,
            pending_jobs=0,
            completed_steps=["office-fe-job-1", "office-fe-job-2"],
            created_at=t_50,
            updated_at=t_35,
            owner="frank",
        ),
        RunStatusReport(
            run_id="office-be-run-1",
            id="office-be-run-1",
            name="be-api-integration-tests",
            state=RunState.DONE,
            outcome=RunOutcome.FAILED,
            total_jobs=1,
            completed_jobs=0,
            failed_jobs=1,
            running_jobs=0,
            pending_jobs=0,
            completed_steps=[],
            created_at=t_42,
            updated_at=t_28,
            owner="grace",
        ),
        RunStatusReport(
            run_id="office-be-run-2",
            id="office-be-run-2",
            name="be-api-integration-tests-rerun",
            state=RunState.DONE,
            outcome=RunOutcome.SUCCEEDED,
            total_jobs=1,
            completed_jobs=1,
            failed_jobs=0,
            running_jobs=0,
            pending_jobs=0,
            completed_steps=["office-be-job-2"],
            created_at=t_20,
            updated_at=t_12,
            owner="eve",
        ),
        RunStatusReport(
            run_id="office-fe-run-2",
            id="office-fe-run-2",
            name="fe-bundle-preview-cancelled",
            state=RunState.DONE,
            outcome=RunOutcome.CANCELLED,
            total_jobs=1,
            completed_jobs=0,
            failed_jobs=0,
            running_jobs=0,
            pending_jobs=0,
            completed_steps=[],
            created_at=t_12,
            updated_at=t_06,
            owner="dave",
        ),
    ]

    jobs = [
        JobSpec(
            id="office-fe-job-1",
            run_id="office-fe-run-1",
            name="fe_compile_assets",
            command="echo fe-assets-built",
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
            assigned_worker_id="fe-pool-01",
            group_path=("teams", "frontend"),
            owner="frank",
            created_at=t_50,
            updated_at=t_42,
            lifecycle_events=(
                JobLifecycleEvent(state=JobState.PENDING, timestamp=t_50),
                JobLifecycleEvent(
                    state=JobState.RUNNING,
                    timestamp=t_50 + timedelta(seconds=20),
                    worker_id="fe-pool-01",
                ),
                JobLifecycleEvent(
                    state=JobState.DONE,
                    outcome=TerminalOutcome.COMPLETED,
                    timestamp=t_42,
                    worker_id="fe-pool-01",
                ),
            ),
        ),
        JobSpec(
            id="office-fe-job-2",
            run_id="office-fe-run-1",
            name="fe_visual_regression",
            command="echo fe-visual-ok",
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
            assigned_worker_id="fe-pool-01",
            group_path=("teams", "frontend"),
            owner="frank",
            created_at=t_42,
            updated_at=t_35,
            lifecycle_events=(
                JobLifecycleEvent(state=JobState.PENDING, timestamp=t_42),
                JobLifecycleEvent(
                    state=JobState.RUNNING,
                    timestamp=t_42 + timedelta(seconds=15),
                    worker_id="fe-pool-01",
                ),
                JobLifecycleEvent(
                    state=JobState.DONE,
                    outcome=TerminalOutcome.COMPLETED,
                    timestamp=t_35,
                    worker_id="fe-pool-01",
                ),
            ),
        ),
        JobSpec(
            id="office-be-job-1",
            run_id="office-be-run-1",
            name="be_schema_migration_check",
            command="echo be-schema-failed",
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.FAILED),
            assigned_worker_id="be-pool-01",
            group_path=("teams", "backend"),
            owner="grace",
            created_at=t_42,
            updated_at=t_28,
            lifecycle_events=(
                JobLifecycleEvent(state=JobState.PENDING, timestamp=t_42),
                JobLifecycleEvent(
                    state=JobState.RUNNING,
                    timestamp=t_42 + timedelta(seconds=12),
                    worker_id="be-pool-01",
                ),
                JobLifecycleEvent(
                    state=JobState.DONE,
                    outcome=TerminalOutcome.FAILED,
                    timestamp=t_28,
                    worker_id="be-pool-01",
                ),
            ),
        ),
        JobSpec(
            id="office-be-job-2",
            run_id="office-be-run-2",
            name="be_schema_migration_check_rerun",
            command="echo be-schema-ok",
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
            assigned_worker_id="cloud-shared-01",
            group_path=("teams", "backend"),
            owner="eve",
            created_at=t_20,
            updated_at=t_12,
            lifecycle_events=(
                JobLifecycleEvent(state=JobState.PENDING, timestamp=t_20),
                JobLifecycleEvent(
                    state=JobState.RUNNING,
                    timestamp=t_20 + timedelta(seconds=10),
                    worker_id="cloud-shared-01",
                ),
                JobLifecycleEvent(
                    state=JobState.DONE,
                    outcome=TerminalOutcome.COMPLETED,
                    timestamp=t_12,
                    worker_id="cloud-shared-01",
                ),
            ),
        ),
        JobSpec(
            id="office-fe-job-3",
            run_id="office-fe-run-2",
            name="fe_preview_deploy",
            command="echo cancelled",
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.CANCELLED),
            assigned_worker_id="frank-laptop",
            group_path=("teams", "frontend"),
            owner="dave",
            created_at=t_12,
            updated_at=t_06,
            lifecycle_events=(
                JobLifecycleEvent(state=JobState.PENDING, timestamp=t_12),
                JobLifecycleEvent(
                    state=JobState.DONE,
                    outcome=TerminalOutcome.CANCELLED,
                    timestamp=t_06,
                ),
            ),
        ),
    ]

    collateral = [
        CollateralBundle(
            id="office-col-fe-approved",
            job_id="office-fe-job-1",
            owner="frank",
            filename="frontend-dist-bundle.tar.gz",
            size_bytes=8192,
            sha256_checksum="b" * 64,
            kind=CollateralKind.BUNDLE,
            tier=CollateralTier.TEMPORARY,
            state=CollateralState.APPROVED,
            staging_uri="s3://staging/frontend-dist-bundle.tar.gz",
            active_uri="s3://active/frontend-dist-bundle.tar.gz",
            ttl_seconds=3600,
            created_at=t_50,
            updated_at=t_42,
        ),
        CollateralBundle(
            id="office-col-be-quarantined",
            job_id="office-be-job-1",
            owner="grace",
            filename="suspicious-fixture-dump.tar.gz",
            size_bytes=16384,
            sha256_checksum="c" * 64,
            kind=CollateralKind.BUNDLE,
            tier=CollateralTier.TEMPORARY,
            state=CollateralState.QUARANTINED,
            quarantine_reason="YARA scan matched suspicious embedded script fixture",
            staging_uri="s3://staging/suspicious-fixture-dump.tar.gz",
            active_uri=None,
            ttl_seconds=3600,
            created_at=t_42,
            updated_at=t_28,
        ),
    ]
    return runs, jobs, collateral


async def seed_office_sqlite_database(db_path: Path) -> None:
    """Create and seed the SQLite database for the demo office environment.

    Args:
        db_path: Target SQLite database file path.

    Notes/Architectural Intent:
        Builds fresh data using the real RBAC and storage adapters so schema
        migrations stay current and all history timestamps remain relative to
        the test execution time.
    """
    now = datetime.now(UTC)
    _seed_office_rbac(db_path, now.isoformat())

    runs, jobs, collateral = _build_office_history(now)
    storage = OciAutonomousDatabaseStorageAdapter(
        database_url=f"sqlite:///{db_path}",
        auto_create_schema=True,
    )
    try:
        for run in runs:
            await storage.record_run(run)
        for job in jobs:
            await storage.record_job(job)
        for bundle in collateral:
            await storage.record_collateral(bundle)
        await storage.flush()
    finally:
        await storage.close()


class AsyncWorkerPool:
    """Manages multiple in-process ``WorkerAgent`` loops for E2E and demo tests.

    Notes/Architectural Intent:
        Runs each simulated office worker as an ``asyncio.Task`` inside the
        pytest process so full ``PERSONAL`` / ``TEAM`` / ``SHARED`` topologies
        execute cleanly on a developer laptop or CI runner without containers.
    """

    def __init__(
        self,
        controller_url: str,
        join_token: str,
        scratch_root: Path,
        *,
        heartbeat_interval_seconds: float = 0.5,
        poll_timeout_seconds: float = 0.5,
    ) -> None:
        """Initialize the worker pool.

        Args:
            controller_url: Base URL of the running ``hexaqueue-server`` instance.
            join_token: Shared cluster join token for worker registration.
            scratch_root: Base directory where per-worker scratch dirs are created.
            heartbeat_interval_seconds: Heartbeat cadence for simulated workers.
            poll_timeout_seconds: Long-poll timeout for simulated workers.
        """
        self._controller_url = controller_url
        self._join_token = join_token
        self._scratch_root = scratch_root
        self._heartbeat_interval = heartbeat_interval_seconds
        self._poll_timeout = poll_timeout_seconds
        self._agents: dict[str, WorkerAgent] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    @property
    def active_worker_ids(self) -> tuple[str, ...]:
        """Return identifiers of currently running workers in insertion order."""
        return tuple(self._tasks.keys())

    async def start(self, worker: str | OfficeWorkerSpec) -> WorkerAgent:
        """Start a worker agent loop by office preset name or explicit spec.

        Args:
            worker: Key into ``OFFICE_WORKERS`` or an ``OfficeWorkerSpec`` instance.

        Returns:
            The running ``WorkerAgent`` instance.

        Raises:
            KeyError: If a string preset name is not found in ``OFFICE_WORKERS``.
        """
        spec = OFFICE_WORKERS[worker] if isinstance(worker, str) else worker
        if spec.worker_id in self._tasks:
            return self._agents[spec.worker_id]

        agent = WorkerAgent(
            config=WorkerAgentConfig(
                controller_url=self._controller_url,
                join_token=self._join_token,
                worker_id=spec.worker_id,
                hostname=spec.hostname,
                ocpus=spec.ocpus,
                memory_mb=spec.memory_mb,
                trust_tier=spec.trust_tier,
                owner_id=spec.owner_id,
                team_id=spec.team_id,
                labels=dict(spec.labels),
                heartbeat_interval_seconds=self._heartbeat_interval,
                poll_timeout_seconds=self._poll_timeout,
                idle_timeout_seconds=0.0,
                scratch_dir=self._scratch_root / spec.worker_id,
            )
        )
        self._agents[spec.worker_id] = agent
        self._tasks[spec.worker_id] = asyncio.create_task(
            agent.run(),
            name=f"office-worker-{spec.worker_id}",
        )
        return agent

    async def start_many(
        self, workers: tuple[str, ...] | list[str]
    ) -> list[WorkerAgent]:
        """Start multiple preset office workers concurrently.

        Args:
            workers: Sequence of preset keys from ``OFFICE_WORKERS``.

        Returns:
            List of started ``WorkerAgent`` instances in input order.
        """
        return [await self.start(worker_id) for worker_id in workers]

    async def stop(self, worker_id: str, timeout: float = 5.0) -> None:
        """Signal and await shutdown for a single running worker.

        Args:
            worker_id: Identifier of the worker to stop.
            timeout: Maximum seconds to wait for graceful task exit.
        """
        agent = self._agents.pop(worker_id, None)
        task = self._tasks.pop(worker_id, None)
        if agent is not None:
            agent._stop_event.set()
        if task is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, timeout=timeout)

    async def stop_all(self, timeout: float = 5.0) -> None:
        """Stop and await all currently running workers."""
        for worker_id in list(self._tasks.keys()):
            await self.stop(worker_id, timeout=timeout)

    async def __aenter__(self) -> AsyncWorkerPool:
        """Enter async context manager returning this pool."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Ensure all worker tasks are cleanly stopped on exit."""
        await self.stop_all()


class ThreadedWorkerPool:
    """Synchronous facade over ``AsyncWorkerPool`` for sync Playwright / SplitView tests.

    Notes/Architectural Intent:
        ``SplitViewNarrator`` uses Playwright's synchronous API, so running
        ``AsyncWorkerPool`` on a dedicated background event-loop thread lets
        demo chapters live-join and disconnect workers synchronously.
    """

    def __init__(
        self,
        controller_url: str,
        join_token: str,
        scratch_root: Path,
        *,
        heartbeat_interval_seconds: float = 0.5,
        poll_timeout_seconds: float = 0.5,
    ) -> None:
        """Initialize a threaded worker pool bound to a background asyncio loop."""
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="office-worker-pool-loop",
            daemon=True,
        )
        self._pool = AsyncWorkerPool(
            controller_url=controller_url,
            join_token=join_token,
            scratch_root=scratch_root,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            poll_timeout_seconds=poll_timeout_seconds,
        )

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def start(self, worker: str | OfficeWorkerSpec) -> None:
        """Start a preset or custom worker on the background loop and wait for task creation."""
        future = asyncio.run_coroutine_threadsafe(self._pool.start(worker), self._loop)
        future.result(timeout=10.0)

    def start_many(self, workers: tuple[str, ...] | list[str]) -> None:
        """Start multiple preset office workers synchronously."""
        future = asyncio.run_coroutine_threadsafe(
            self._pool.start_many(workers), self._loop
        )
        future.result(timeout=10.0)

    def stop(self, worker_id: str, timeout: float = 5.0) -> None:
        """Stop a single running worker and wait for graceful exit."""
        future = asyncio.run_coroutine_threadsafe(
            self._pool.stop(worker_id, timeout=timeout), self._loop
        )
        future.result(timeout=timeout + 5.0)

    def close(self, timeout: float = 5.0) -> None:
        """Stop all workers and shut down the background event-loop thread."""
        if self._loop.is_running():
            future = asyncio.run_coroutine_threadsafe(
                self._pool.stop_all(timeout=timeout), self._loop
            )
            with contextlib.suppress(Exception):
                future.result(timeout=timeout + 5.0)
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread.is_alive():
            self._thread.join(timeout=timeout + 2.0)

    def __enter__(self) -> ThreadedWorkerPool:
        """Start the background asyncio thread and return this pool."""
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Stop all workers and join the background thread on exit."""
        self.close()


__all__ = [
    "AsyncWorkerPool",
    "OFFICE_PASSWORD",
    "OFFICE_PERSONAS",
    "OFFICE_TEAMS",
    "OFFICE_WORKERS",
    "OfficePersona",
    "OfficeWorkerSpec",
    "seed_office_sqlite_database",
    "ThreadedWorkerPool",
]
