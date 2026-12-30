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
from pathlib import Path
from typing import Any

import httpx
import pytest
from playwright.async_api import BrowserContext, Page, async_playwright, expect

from hexaqueue_worker.adapters.agent import WorkerAgent, WorkerAgentConfig

AXE_CORE_CDN_URL = "https://cdnjs.cloudflare.com/ajax/libs/axe-core/4.10.2/axe.min.js"

_ADMIN_TOKEN = "e2e-prod-admin-token"
_JOIN_TOKEN = "e2e-prod-join-token"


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

                    # Let any Quasar tooltip exit transition settle before axe-core scans contrast.
                    await page.evaluate(
                        "() => Promise.all(document.getAnimations({subtree: true}).map(a => a.finished.catch(() => {})))"
                    )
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
