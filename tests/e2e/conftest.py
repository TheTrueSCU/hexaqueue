"""Shared fixtures for end-to-end tests exercising the 2-process production stack.

Notes/Architectural Intent:
    Spawns an independent SQLite-backed ``hexaqueue-server`` process and a
    standalone ``hexaqueue-dashboard`` process connected over localhost HTTP.
    Keeping this fixture in ``conftest.py`` lets both lean ``@pytest.mark.e2e``
    tests and richer ``@pytest.mark.demo`` walkthroughs share the exact same
    process lifecycle without duplicating server bootstrap code.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hexastack_fastapi.testing.server import EphemeralServer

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
from hexaqueue_server.adapters.storage.oracle import (
    OciAutonomousDatabaseStorageAdapter,
)
from hexaqueue_server.domain.models import RunStatusReport
from tests.e2e.office_seed import seed_office_sqlite_database

E2E_ADMIN_TOKEN = "e2e-prod-admin-token"
E2E_JOIN_TOKEN = "e2e-prod-join-token"

_SERVER_APP_CODE = """
import os
import uvicorn
from hexaqueue_server.adapters.api.app import create_server_app

os.environ["HEXAQUEUE_REQUIRE_HTTPS"] = "0"
os.environ["HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN"] = "0"
os.environ["HEXAQUEUE_ADMIN_TOKEN"] = "e2e-prod-admin-token"
os.environ["HEXAQUEUE_JOIN_TOKEN"] = "e2e-prod-join-token"
os.environ["HEXAQUEUE_DATABASE_URL"] = "{database_url}"

app = create_server_app()
uvicorn.run(app, host="127.0.0.1", port={port}, log_level="warning")
"""

_DASHBOARD_APP_CODE = """
import os
import uvicorn
from hexastack_auth.adapters.password import Pbkdf2PasswordHasher
from hexaqueue_dashboard.adapters.auth import DashboardAuthManager
from hexaqueue_server.adapters.rbac_store import InMemoryRbacPolicyAdapter
from hexaqueue_dashboard.infra.app import create_standalone_dashboard_app

os.environ["HEXAQUEUE_REQUIRE_HTTPS"] = "0"
os.environ["HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN"] = "0"
os.environ["HEXAQUEUE_ADMIN_TOKEN"] = "e2e-prod-admin-token"

auth_manager = DashboardAuthManager(
    jwt_secret="e2e-two-process-secret-key-0123456789abcdef",
    rbac_store=InMemoryRbacPolicyAdapter(),
    admin_user="e2e-admin",
    admin_password_hash=Pbkdf2PasswordHasher().hash_password("e2e-secret-pass"),
)
app = create_standalone_dashboard_app(
    controller_url="{controller_url}",
    auth_manager=auth_manager,
    enable_ui=True,
)
uvicorn.run(app, host="127.0.0.1", port={port}, log_level="warning")
"""


async def seed_minimal_sqlite_database(db_path: Path) -> None:
    """Populate a SQLite database with minimal historical runs, jobs, and collateral.

    Args:
        db_path: Filesystem path to the SQLite database file to initialize and seed.

    Notes/Architectural Intent:
        Provides a lean, deterministic baseline for ``@pytest.mark.e2e`` tests
        using timestamps relative to ``datetime.now(UTC)`` so Gantt timelines and
        flow metrics always fall inside default dashboard windows.
    """
    now = datetime.now(UTC)
    t_start = now - timedelta(minutes=25)
    t_mid = now - timedelta(minutes=18)
    t_end = now - timedelta(minutes=10)

    storage = OciAutonomousDatabaseStorageAdapter(
        database_url=f"sqlite:///{db_path}",
        auto_create_schema=True,
    )
    try:
        seed_run = RunStatusReport(
            run_id="seed-hist-run-1",
            id="seed-hist-run-1",
            name="nightly-seed-history",
            state=RunState.DONE,
            outcome=RunOutcome.SUCCEEDED,
            total_jobs=2,
            completed_jobs=2,
            failed_jobs=0,
            running_jobs=0,
            pending_jobs=0,
            completed_steps=["seed-hist-job-1", "seed-hist-job-2"],
            created_at=t_start,
            updated_at=t_end,
            owner="e2e-admin",
        )
        await storage.record_run(seed_run)

        job_1 = JobSpec(
            id="seed-hist-job-1",
            run_id="seed-hist-run-1",
            name="seed_build_job",
            command="echo seed-build",
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
            assigned_worker_id="seed-worker-1",
            group_path=("packages", "core"),
            owner="e2e-admin",
            created_at=t_start,
            updated_at=t_mid,
            lifecycle_events=(
                JobLifecycleEvent(
                    state=JobState.PENDING,
                    timestamp=t_start,
                ),
                JobLifecycleEvent(
                    state=JobState.RUNNING,
                    timestamp=t_start + timedelta(seconds=15),
                    worker_id="seed-worker-1",
                ),
                JobLifecycleEvent(
                    state=JobState.DONE,
                    outcome=TerminalOutcome.COMPLETED,
                    timestamp=t_mid,
                    worker_id="seed-worker-1",
                ),
            ),
        )
        job_2 = JobSpec(
            id="seed-hist-job-2",
            run_id="seed-hist-run-1",
            name="seed_test_job",
            command="echo seed-test",
            status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
            assigned_worker_id="seed-worker-1",
            group_path=("packages", "core"),
            owner="e2e-admin",
            created_at=t_start,
            updated_at=t_end,
            lifecycle_events=(
                JobLifecycleEvent(
                    state=JobState.PENDING,
                    timestamp=t_mid,
                ),
                JobLifecycleEvent(
                    state=JobState.RUNNING,
                    timestamp=t_mid + timedelta(seconds=10),
                    worker_id="seed-worker-1",
                ),
                JobLifecycleEvent(
                    state=JobState.DONE,
                    outcome=TerminalOutcome.COMPLETED,
                    timestamp=t_end,
                    worker_id="seed-worker-1",
                ),
            ),
        )
        await storage.record_job(job_1)
        await storage.record_job(job_2)

        bundle = CollateralBundle(
            id="seed-col-1",
            job_id="seed-hist-job-1",
            owner="e2e-admin",
            filename="seed-workspace.tar.gz",
            size_bytes=4096,
            sha256_checksum="a" * 64,
            kind=CollateralKind.BUNDLE,
            tier=CollateralTier.TEMPORARY,
            state=CollateralState.APPROVED,
            staging_uri="s3://staging/seed-workspace.tar.gz",
            active_uri="s3://active/seed-workspace.tar.gz",
            ttl_seconds=3600,
            created_at=t_start,
            updated_at=t_end,
        )
        await storage.record_collateral(bundle)
        await storage.flush()
    finally:
        await storage.close()


_OFFICE_SERVER_APP_CODE = """
import os
import uvicorn
from hexaqueue_server.adapters.api.app import create_server_app

os.environ["HEXAQUEUE_REQUIRE_HTTPS"] = "0"
os.environ["HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN"] = "0"
os.environ["HEXAQUEUE_ADMIN_TOKEN"] = "e2e-prod-admin-token"
os.environ["HEXAQUEUE_JOIN_TOKEN"] = "e2e-prod-join-token"
os.environ["HEXAQUEUE_DATABASE_URL"] = "{database_url}"
os.environ["HEXAQUEUE_RBAC_DB_PATH"] = "{db_path}"

app = create_server_app()
uvicorn.run(app, host="127.0.0.1", port={port}, log_level="warning")
"""

_OFFICE_DASHBOARD_APP_CODE = """
import os
import uvicorn
from hexaqueue_dashboard.adapters.auth import DashboardAuthManager
from hexaqueue_server.adapters.rbac_store import SqliteRbacPolicyAdapter
from hexaqueue_dashboard.infra.app import create_standalone_dashboard_app

os.environ["HEXAQUEUE_REQUIRE_HTTPS"] = "0"
os.environ["HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN"] = "0"
os.environ["HEXAQUEUE_ADMIN_TOKEN"] = "e2e-prod-admin-token"

auth_manager = DashboardAuthManager(
    jwt_secret="e2e-two-process-secret-key-0123456789abcdef",
    rbac_store=SqliteRbacPolicyAdapter(db_path="{db_path}"),
)
app = create_standalone_dashboard_app(
    controller_url="{controller_url}",
    auth_manager=auth_manager,
    enable_ui=True,
)
uvicorn.run(app, host="127.0.0.1", port={port}, log_level="warning")
"""


@pytest.fixture(scope="module")
def two_process_stack(
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[tuple[str, str, Path]]:
    """Spawn independent SQLite-backed hexaqueue-server and standalone dashboard.

    Args:
        tmp_path_factory: Pytest factory for creating an isolated SQLite temp directory.

    Yields:
        Tuple of ``(server_base_url, dashboard_ui_url, sqlite_db_path)``.

    Notes/Architectural Intent:
        Mirrors the OCI 2-process production topology hermetically on localhost
        so E2E tests exercise real HTTP serialization, JWT auth, and SQLite
        persistence across separate controller and dashboard processes.
    """
    db_path = tmp_path_factory.mktemp("sqlite_e2e") / "hexaqueue_e2e.db"
    asyncio.run(seed_minimal_sqlite_database(db_path))

    server_code = _OFFICE_SERVER_APP_CODE.replace(
        "{database_url}", f"sqlite:///{db_path}"
    ).replace("{db_path}", str(db_path))
    server_proc = EphemeralServer(app_factory_code=server_code)
    server_url = server_proc.start(ready_path="/health/ready", timeout=30.0)
    try:
        dash_code = _DASHBOARD_APP_CODE.replace("{controller_url}", server_url)
        dash_proc = EphemeralServer(app_factory_code=dash_code)
        dash_url = dash_proc.start(ready_path="/dashboard/ui", timeout=30.0)
        try:
            yield server_url, f"{dash_url}/dashboard/ui", db_path
        finally:
            dash_proc.stop()
    finally:
        server_proc.stop()


@pytest.fixture(scope="module")
def office_stack(
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[tuple[str, str, Path]]:
    """Spawn a 2-process stack seeded with the demo office org and history.

    Args:
        tmp_path_factory: Pytest factory for creating an isolated SQLite temp directory.

    Yields:
        Tuple of ``(server_base_url, dashboard_ui_url, sqlite_db_path)``.

    Notes/Architectural Intent:
        Shares a single SQLite database across both controller and dashboard
        ``SqliteRbacPolicyAdapter`` instances so ``alice``–``grace`` logins and
        ``frontend``/``backend`` team memberships remain consistent across
        CLI, API, and Dashboard surfaces.
    """
    db_path = tmp_path_factory.mktemp("sqlite_office") / "hexaqueue_office.db"
    asyncio.run(seed_office_sqlite_database(db_path))

    server_code = _OFFICE_SERVER_APP_CODE.replace(
        "{database_url}", f"sqlite:///{db_path}"
    ).replace("{db_path}", str(db_path))
    server_proc = EphemeralServer(app_factory_code=server_code)
    server_url = server_proc.start(ready_path="/health/ready", timeout=30.0)
    try:
        dash_code = _OFFICE_DASHBOARD_APP_CODE.replace(
            "{controller_url}", server_url
        ).replace("{db_path}", str(db_path))
        dash_proc = EphemeralServer(app_factory_code=dash_code)
        dash_url = dash_proc.start(ready_path="/dashboard/ui", timeout=30.0)
        try:
            yield server_url, f"{dash_url}/dashboard/ui", db_path
        finally:
            dash_proc.stop()
    finally:
        server_proc.stop()
