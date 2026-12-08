"""End-to-end 2-process production stack Playwright + WorkerAgent test.

Notes/Architectural Intent:
    Exercises the exact OCI production 2-process topology hermetically:
    Process 1 runs `hexaqueue-server` (`create_server_app` with worker pool),
    Process 2 runs standalone `hexaqueue-dashboard` (`create_standalone_dashboard_app`),
    and a real `WorkerAgent` registers, leases a submitted job, streams logs,
    and reports completion across HTTP boundaries to the Chromium browser.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import httpx
import pytest
from hexastack_fastapi.testing.server import EphemeralServer
from playwright.async_api import Page, async_playwright, expect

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


@pytest.fixture(scope="module")
def two_process_stack() -> Generator[tuple[str, str]]:
    """Spawn independent hexaqueue-server and standalone hexaqueue-dashboard processes.

    Yields:
        Tuple of ``(server_base_url, dashboard_ui_url)``.
    """
    server_proc = EphemeralServer(app_factory_code=_SERVER_APP_CODE)
    server_url = server_proc.start(ready_path="/health/ready", timeout=30.0)
    try:
        dash_code = _DASHBOARD_APP_CODE.replace("{controller_url}", server_url)
        dash_proc = EphemeralServer(app_factory_code=dash_code)
        dash_url = dash_proc.start(ready_path="/dashboard/ui", timeout=30.0)
        try:
            yield server_url, f"{dash_url}/dashboard/ui"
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


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_two_process_production_stack_e2e(
    two_process_stack: tuple[str, str],
    tmp_path: Path,
) -> None:
    """Verify 2-process server + standalone dashboard + WorkerAgent end-to-end flow.

    Args:
        two_process_stack: Fixture yielding ``(server_url, dashboard_ui_url)``.
        tmp_path: Temporary directory for WorkerAgent scratch workspace.
    """
    server_url, dashboard_ui_url = two_process_stack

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
    worker_task = asyncio.create_task(agent.run())

    try:
        async with httpx.AsyncClient(
            base_url=server_url,
            headers={"X-Hexaqueue-Admin-Token": _ADMIN_TOKEN},
            timeout=10.0,
        ) as client:
            submit_resp = await client.post(
                "/v1/runs",
                json={
                    "run_spec": {"id": "prod-e2e-run-1", "name": "two-process-e2e"},
                    "jobs": [
                        {
                            "id": "prod-e2e-job-1",
                            "run_id": "prod-e2e-run-1",
                            "name": "two_process_e2e_job",
                            "command": "echo two-process-e2e-ok",
                        }
                    ],
                },
            )
            submit_status = submit_resp.status_code
            assert submit_status == 201

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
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

                # 1. Verify worker registration and topology propagation
                await page.get_by_role(
                    "button", name="Switch to Active Nodes and Topology view"
                ).click()
                await expect(
                    page.get_by_role("cell", name="e2e-prod-worker-1", exact=True)
                ).to_be_visible(timeout=15000)

                topology_locator = page.locator(
                    '[aria-label="Hexaqueue cluster topology diagram"]'
                )
                await expect(topology_locator).to_be_visible(timeout=10000)
                topo_html = html.unescape(await topology_locator.inner_html())
                assert "e2e-prod-worker-1" in topo_html

                # 2. Verify job completion and streamed logs in Jobs view
                await page.get_by_role("button", name="Switch to Jobs view").click()
                await expect(page.get_by_text("two_process_e2e_job")).to_be_visible(
                    timeout=10000
                )
                await expect(page.get_by_text("COMPLETED").first).to_be_visible(
                    timeout=15000
                )

                await page.get_by_role(
                    "button", name="Inspect job prod-e2e-job-1"
                ).click()
                await expect(page.get_by_text("Execution Logs")).to_be_visible(
                    timeout=10000
                )
                await expect(page.get_by_label("Job execution logs")).to_contain_text(
                    "two-process-e2e-ok",
                    timeout=10000,
                )

                # 3. WCAG 2.1 AA audit
                violations = await _run_axe_scan(page)
                critical = [
                    v for v in violations if v.get("impact") in ("critical", "serious")
                ]
                crit_count = len(critical)
                assert crit_count == 0, (
                    f"Accessibility violations on 2-process E2E: {critical}"
                )
            finally:
                await browser.close()
    finally:
        agent._stop_event.set()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(worker_task, timeout=5.0)
