"""End-to-end 2-process production stack Playwright + SQLite + WorkerAgent test.

Notes/Architectural Intent:
    Exercises the exact OCI production 2-process topology hermetically with a
    pre-seeded SQLite database (`HEXAQUEUE_DATABASE_URL=sqlite:///...`),
    verifies initial seeded state across dashboard views, drives a full sequence
    of live API + WorkerAgent + UI events, and supports optional Playwright
    video recording (`HEXAQUEUE_E2E_RECORD_VIDEO_DIR`) for demo captures.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import json
import os
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from hexastack_fastapi.testing.server import EphemeralServer
from playwright.async_api import BrowserContext, Page, async_playwright, expect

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
from hexaqueue_worker.adapters.agent import WorkerAgent, WorkerAgentConfig

AXE_CORE_CDN_URL = "https://cdnjs.cloudflare.com/ajax/libs/axe-core/4.10.2/axe.min.js"

_ADMIN_TOKEN = "e2e-prod-admin-token"
_JOIN_TOKEN = "e2e-prod-join-token"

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
from hexaqueue_dashboard.adapters.rbac_store import InMemoryRbacPolicyAdapter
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


async def _seed_sqlite_database(db_path: Path) -> None:
    """Populate a SQLite database with historical runs, jobs, and collateral."""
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


@pytest.fixture(scope="module")
def two_process_stack(
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[tuple[str, str, Path]]:
    """Spawn independent SQLite-backed hexaqueue-server and standalone dashboard.

    Yields:
        Tuple of ``(server_base_url, dashboard_ui_url, sqlite_db_path)``.
    """
    db_path = tmp_path_factory.mktemp("sqlite_e2e") / "hexaqueue_e2e.db"
    asyncio.run(_seed_sqlite_database(db_path))

    server_code = _SERVER_APP_CODE.replace("{database_url}", f"sqlite:///{db_path}")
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


async def _run_axe_scan(page: Page) -> list[dict[str, Any]]:
    """Inject axe-core and return WCAG 2.1 AA violations."""
    has_axe = await page.evaluate("() => typeof window.axe !== 'undefined'")
    if not has_axe:
        await page.add_script_tag(url=AXE_CORE_CDN_URL)
        await page.wait_for_function("() => typeof window.axe !== 'undefined'")

    results_json = await page.evaluate(
        """async () => {
            const res = await window.axe.run(document, {
                runOnly: {
                    type: 'tag',
                    values: ['wcag2a', 'wcag2aa', 'wcag21aa']
                },
                rules: {
                    'aria-progressbar-name': { enabled: false }
                }
            });
            return JSON.stringify(res.violations || []);
        }"""
    )
    return json.loads(results_json)


def _new_browser_context_kwargs() -> dict[str, Any]:
    """Build Playwright BrowserContext kwargs, enabling video capture if configured."""
    kwargs: dict[str, Any] = {"viewport": {"width": 1280, "height": 720}}
    video_dir = os.environ.get("HEXAQUEUE_E2E_RECORD_VIDEO_DIR", "").strip()
    if video_dir:
        Path(video_dir).mkdir(parents=True, exist_ok=True)
        kwargs["record_video_dir"] = video_dir
        kwargs["record_video_size"] = {"width": 1280, "height": 720}
    return kwargs


async def _verify_seeded_views(page: Page) -> None:
    """Verify SQLite-seeded History Explorer and Collateral views render properly."""
    await page.get_by_role("button", name="Switch to History Explorer view").click()
    await expect(page.get_by_text("History Explorer", exact=True).last).to_be_visible()
    await expect(page.get_by_text("seed_build_job").first).to_be_visible(timeout=10000)
    await expect(page.get_by_text("seed_test_job").first).to_be_visible(timeout=10000)
    await page.get_by_role("button", name="Explore runs history").click()
    await expect(page.get_by_text("nightly-seed-history").first).to_be_visible(
        timeout=10000
    )
    await page.get_by_role("button", name="Explore activity timeline Gantt").click()
    await expect(
        page.get_by_role("button", name="Inspect run seed-hist-run-1")
    ).to_be_visible(timeout=10000)
    await page.get_by_role("button", name="Explore job and worker flow metrics").click()
    await expect(page.get_by_text("Pending (Queue Wait) Latency")).to_be_visible(
        timeout=10000
    )
    await expect(page.get_by_text("Worker Lifetimes & Idle Time")).to_be_visible(
        timeout=10000
    )

    await page.get_by_role(
        "button", name="Switch to Collateral and Quarantine view"
    ).click()
    await expect(
        page.get_by_text("Collateral & Quarantine", exact=True).last
    ).to_be_visible()
    await expect(
        page.get_by_role("button", name="Configure collateral GC settings")
    ).to_be_visible(timeout=10000)


async def _verify_live_events_and_views(
    page: Page,
    client: httpx.AsyncClient,
) -> None:
    """Drive live job/hold/release/worker events and assert UI + API state updates."""
    # 1. Verify worker registration and topology propagation
    await page.get_by_role(
        "button", name="Switch to Active Nodes and Topology view"
    ).click()
    await expect(
        page.get_by_role("cell", name="e2e-prod-worker-1", exact=True)
    ).to_be_visible(timeout=15000)

    topology_locator = page.locator('[aria-label="Hexaqueue cluster topology diagram"]')
    await expect(topology_locator).to_be_visible(timeout=10000)
    topo_html = html.unescape(await topology_locator.inner_html())
    assert "e2e-prod-worker-1" in topo_html

    # 2. Verify Fair-Share & Quotas view
    await page.get_by_role(
        "button", name="Switch to Fair-Share and Quotas view"
    ).click()
    await expect(page.get_by_text("Fair-Share & OCI Pool Quotas")).to_be_visible(
        timeout=10000
    )

    # 3. Verify Runs & DAG Tree view reflects live grouped run
    await page.get_by_role("button", name="Switch to Runs and DAG view").click()
    await expect(page.get_by_text("two-process-e2e").first).to_be_visible(timeout=10000)

    # 4. Verify Jobs view shows completed parent/child jobs, then submit & cancel a second run
    await page.get_by_role("button", name="Switch to Jobs view").click()
    await expect(page.get_by_text("two_process_e2e_job").first).to_be_visible(
        timeout=10000
    )
    await expect(page.get_by_text("COMPLETED", exact=True).first).to_be_visible(
        timeout=15000
    )

    cancel_submit = await client.post(
        "/v1/runs",
        json={
            "run_spec": {"id": "prod-e2e-run-2", "name": "two-process-cancel-e2e"},
            "jobs": [
                {
                    "id": "prod-e2e-job-cancel",
                    "run_id": "prod-e2e-run-2",
                    "name": "cancellable_e2e_job",
                    "command": "sleep 30",
                }
            ],
        },
    )
    assert cancel_submit.status_code == 201
    cancel_resp = await client.post("/v1/jobs/prod-e2e-job-cancel/cancel")
    assert cancel_resp.status_code == 200
    await expect(page.get_by_text("cancellable_e2e_job").first).to_be_visible(
        timeout=10000
    )
    await expect(page.get_by_text("CANCELLED", exact=True).first).to_be_visible(
        timeout=10000
    )

    # 5. Inspect job logs and scheduler explainability
    await page.get_by_role("button", name="Inspect job prod-e2e-job-1").click()
    await expect(page.get_by_text("Execution Logs")).to_be_visible(timeout=10000)
    await expect(page.get_by_label("Job execution logs")).to_contain_text(
        "two-process-e2e-ok",
        timeout=10000,
    )
    await expect(page.get_by_text("DAG Relationships")).to_be_visible(timeout=10000)
    await expect(page.get_by_text("State Timeline")).to_be_visible(timeout=10000)


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_two_process_production_stack_e2e(
    two_process_stack: tuple[str, str, Path],
    tmp_path: Path,
) -> None:
    """Verify full-gamut 2-process SQLite + API + WorkerAgent + Dashboard E2E flow.

    Args:
        two_process_stack: Fixture yielding ``(server_url, dashboard_ui_url, db_path)``.
        tmp_path: Temporary directory for WorkerAgent scratch workspace.
    """
    server_url, dashboard_ui_url, db_path = two_process_stack
    assert db_path.exists()

    agent = WorkerAgent(
        config=WorkerAgentConfig(
            controller_url=server_url,
            join_token=_JOIN_TOKEN,
            worker_id="e2e-prod-worker-1",
            hostname="prod-worker-1.local",
            ocpus=2,
            memory_mb=4096,
            heartbeat_interval_seconds=0.5,
            poll_timeout_seconds=0.5,
            idle_timeout_seconds=0.0,
            scratch_dir=tmp_path / "scratch",
        )
    )
    worker_task: asyncio.Task[None] | None = None

    try:
        async with httpx.AsyncClient(
            base_url=server_url,
            headers={"X-Hexaqueue-Admin-Token": _ADMIN_TOKEN},
            timeout=10.0,
        ) as client:
            ready_resp = await client.get("/health/ready")
            assert ready_resp.status_code == 200
            budget_resp = await client.get(
                "/v1/budget/strategy",
                headers={"X-Hexaqueue-Roles": "finops"},
            )
            assert budget_resp.status_code == 200

            submit_resp = await client.post(
                "/v1/runs",
                json={
                    "run_spec": {"id": "prod-e2e-run-1", "name": "two-process-e2e"},
                    "jobs": [
                        {
                            "id": "prod-e2e-job-1",
                            "run_id": "prod-e2e-run-1",
                            "name": "two_process_e2e_job",
                            "group_path": ["packages", "e2e"],
                            "command": "echo two-process-e2e-ok",
                        },
                        {
                            "id": "prod-e2e-job-2",
                            "run_id": "prod-e2e-run-1",
                            "name": "child_e2e_job",
                            "group_path": ["packages", "e2e"],
                            "command": "echo child-ok",
                        },
                    ],
                    "dependencies": {"prod-e2e-job-2": ["prod-e2e-job-1"]},
                },
            )
            assert submit_resp.status_code == 201

            worker_task = asyncio.create_task(agent.run())

            slow_mo = int(os.environ.get("HEXAQUEUE_E2E_SLOW_MO_MS", "0") or "0")
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(slow_mo=slow_mo)
                context: BrowserContext = await browser.new_context(
                    **_new_browser_context_kwargs()
                )
                page = await context.new_page()
                try:
                    await page.goto(dashboard_ui_url)
                    await expect(
                        page.get_by_text("Hexaqueue Operator Sign In")
                    ).to_be_visible()

                    await page.get_by_label("Username").fill("e2e-admin")
                    await page.get_by_label("Web Password / CI Token").fill(
                        "e2e-secret-pass"
                    )
                    await page.get_by_role(
                        "button", name="Sign in to Hexaqueue Dashboard"
                    ).click()

                    await expect(
                        page.get_by_text("Hexaqueue Operator Console")
                    ).to_be_visible()

                    await _verify_seeded_views(page)
                    await _verify_live_events_and_views(page, client)

                    violations = await _run_axe_scan(page)
                    critical = [
                        v
                        for v in violations
                        if v.get("impact") in ("critical", "serious")
                    ]
                    assert len(critical) == 0, (
                        f"Accessibility violations on 2-process E2E: {critical}"
                    )
                finally:
                    await context.close()
                    await browser.close()

            run_final = await client.get("/v1/runs/prod-e2e-run-1")
            assert run_final.status_code == 200
            run_data = run_final.json()
            assert run_data["completed_jobs"] == 2
            assert run_data["state"] == "DONE"
    finally:
        agent._stop_event.set()
        if worker_task is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(worker_task, timeout=5.0)
