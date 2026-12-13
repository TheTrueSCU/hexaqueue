"""Playwright + axe-core WCAG 2.1 AA accessibility tests for Hexaqueue Dashboard.

Notes/Architectural Intent:
    Validates that the NiceGUI operator login card and authenticated operator
    console at `/dashboard/ui` satisfy WCAG 2.1 AA standards with zero
    critical or serious axe-core violations.
"""

from __future__ import annotations

import json
import os
from collections.abc import Generator
from typing import Any

import pytest
from hexastack_fastapi.testing.server import EphemeralServer
from playwright.async_api import Page, async_playwright, expect

AXE_CORE_CDN_URL = "https://cdnjs.cloudflare.com/ajax/libs/axe-core/4.10.2/axe.min.js"

DASHBOARD_E2E_APP_CODE = """
import asyncio
import os
import uvicorn
from hexastack_auth.adapters.password import Pbkdf2PasswordHasher
from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_dashboard.adapters.auth import DashboardAuthManager
from hexaqueue_dashboard.adapters.rbac_store import InMemoryRbacPolicyAdapter
from hexaqueue_dashboard.infra.app import create_dashboard_app
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.domain.models import RunSubmission
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline

os.environ["HEXAQUEUE_REQUIRE_HTTPS"] = "0"
os.environ["HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN"] = "0"

queue = InMemoryJobQueueAdapter()
controller = LocalSchedulerControllerAdapter(queue=queue)
asyncio.run(
    controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="a11y-run-1", name="a11y-audit-run"),
            jobs=[
                JobSpec(
                    id="a11y-job-1",
                    run_id="a11y-run-1",
                    name="wcag_audit_job",
                    command="echo ok",
                )
            ],
        )
    )
)
asyncio.run(
    controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="a11y-run-2", name="a11y-grouped-run"),
            jobs=[
                JobSpec(
                    id="a11y-job-2a",
                    run_id="a11y-run-2",
                    name="grouped_parent_job",
                    group_path=("packages", "core"),
                    command="echo parent",
                ),
                JobSpec(
                    id="a11y-job-2b",
                    run_id="a11y-run-2",
                    name="grouped_child_job",
                    group_path=("packages", "core"),
                    command="echo child",
                ),
            ],
            dependencies={{"a11y-job-2b": ["a11y-job-2a"]}},
        )
    )
)
pipeline = create_hexaqueue_execution_pipeline(controller=controller)
auth_manager = DashboardAuthManager(
    jwt_secret="e2e-a11y-test-secret-key-0123456789abcdef",
    rbac_store=InMemoryRbacPolicyAdapter(),
    admin_user="e2e-admin",
    admin_password_hash=Pbkdf2PasswordHasher().hash_password("e2e-secret-pass"),
)
app = create_dashboard_app(
    pipeline=pipeline,
    auth_manager=auth_manager,
    enable_ui=True,
)
uvicorn.run(app, host="127.0.0.1", port={port}, log_level="warning")
"""


@pytest.fixture(scope="module")
def dashboard_server() -> Generator[str]:
    """Spawn an ephemeral Hexaqueue Dashboard FastAPI + NiceGUI server or use live target URL."""
    live_url = os.environ.get("HEXAQUEUE_E2E_DASHBOARD_URL", "").strip()
    if live_url:
        yield live_url
        return
    server = EphemeralServer(app_factory_code=DASHBOARD_E2E_APP_CODE)
    url = server.start(ready_path="/dashboard/ui", timeout=30.0)
    yield f"{url}/dashboard/ui"
    server.stop()


async def run_axe_scan(page: Page) -> list[dict[str, Any]]:
    """Inject axe-core and execute a WCAG 2.1 AA audit against the current page.

    Args:
        page: Active Playwright Page instance.

    Returns:
        List of axe-core violation dictionaries.
    """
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


async def _wait_for_ui_settle(page: Page, selector: str | None = None) -> None:
    """Wait deterministically for active Web/CSS animations and layout rects to settle.

    Args:
        page: Active Playwright Page instance.
        selector: Optional CSS selector whose last matching element must hold a
            stable bounding rect across consecutive animation frames.
    """
    await page.evaluate(
        """async (sel) => {
            const deadline = performance.now() + 3000;
            const nextFrame = () => new Promise((r) => requestAnimationFrame(() => r()));
            while (performance.now() < deadline) {
                const running = document.getAnimations({ subtree: true }).filter(
                    (a) => a.playState === 'running' && a.effect && a.effect.getComputedTiming().iterations !== Infinity
                );
                if (running.length === 0) break;
                await Promise.race([
                    Promise.allSettled(running.map((a) => a.finished)),
                    new Promise((r) => setTimeout(r, 150)),
                ]);
                await nextFrame();
            }
            await nextFrame();
            if (sel) {
                const el = Array.from(document.querySelectorAll(sel)).at(-1);
                if (el) {
                    let prev = el.getBoundingClientRect();
                    for (let i = 0; i < 12; i++) {
                        await nextFrame();
                        const cur = el.getBoundingClientRect();
                        if (
                            Math.abs(cur.x - prev.x) < 0.5 &&
                            Math.abs(cur.y - prev.y) < 0.5 &&
                            Math.abs(cur.width - prev.width) < 0.5 &&
                            Math.abs(cur.height - prev.height) < 0.5
                        ) {
                            break;
                        }
                        prev = cur;
                    }
                }
            }
        }""",
        selector,
    )


async def _assert_layout_geometry_invariants(
    page: Page, view_name: str, viewport_width: int
) -> None:
    """Assert zero horizontal overflow, zero clipped controls, and WCAG 2.5.8 target size."""
    if viewport_width < 768:
        await page.wait_for_function(
            "() => document.querySelectorAll('.hq-responsive-table:not(.q-table--grid)').length === 0"
        )
    await _wait_for_ui_settle(page)
    report = await page.evaluate(
        """(vpWidth) => {
            const scrollWidth = document.documentElement.scrollWidth;
            const innerWidth = window.innerWidth;
            const clipped = [];
            const undersized = [];
            const controls = document.querySelectorAll('button, [role="button"]');
            for (const el of controls) {
                if (el.getAttribute('aria-hidden') === 'true') continue;
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') continue;
                const r = el.getBoundingClientRect();
                if (r.width === 0 || r.height === 0) continue;
                if (r.left < -1 || r.right > vpWidth + 1) {
                    clipped.push({
                        label: (el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 40),
                        left: r.left,
                        right: r.right,
                    });
                }
                if (r.width < 24 || r.height < 24) {
                    undersized.push({
                        label: (el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 40),
                        width: r.width,
                        height: r.height,
                    });
                }
            }
            return { scrollWidth, innerWidth, clipped, undersized };
        }""",
        viewport_width,
    )
    scroll_width = int(report["scrollWidth"])
    inner_width = int(report["innerWidth"])
    assert scroll_width <= inner_width, (
        f"Horizontal page overflow on {view_name}: "
        f"scrollWidth={scroll_width} > innerWidth={inner_width}"
    )
    assert report["clipped"] == [], (
        f"Controls clipped outside {viewport_width}px on {view_name}: {report['clipped']}"
    )
    assert report["undersized"] == [], (
        f"Interactive controls below 24x24px WCAG 2.5.8 target size on {view_name}: {report['undersized']}"
    )


async def _assert_wcag_and_layout(
    page: Page, view_name: str, viewport_width: int
) -> None:
    """Run DOM layout geometry invariants and axe-core WCAG 2.1 AA audit."""
    await _assert_layout_geometry_invariants(page, view_name, viewport_width)
    violations = await run_axe_scan(page)
    critical = [v for v in violations if v.get("impact") in ("critical", "serious")]
    crit_count = len(critical)
    assert crit_count == 0, f"Accessibility violations on {view_name}: {critical}"


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_dashboard_ui_wcag_accessibility(
    dashboard_server: str,
) -> None:
    """Verify Hexaqueue Dashboard login and console views pass WCAG 2.1 AA audits.

    Args:
        dashboard_server: Base URL to the running `/dashboard/ui` endpoint.
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page()
        try:
            await _run_dashboard_wcag_checks(page, dashboard_server)
        finally:
            await browser.close()


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "viewport",
    [(390, 844), (667, 375), (768, 1024), (1280, 720)],
    ids=[
        "mobile-portrait",
        "mobile-landscape-sm",
        "tablet-md",
        "laptop-lg",
    ],
)
async def test_dashboard_ui_responsive_matrix(
    dashboard_server: str,
    viewport: tuple[int, int],
) -> None:
    """Verify responsive layout, breakpoint column rules, drawer bounds, and WCAG 2.1 AA across 4 viewports.

    Args:
        dashboard_server: Base URL to the running `/dashboard/ui` endpoint.
        viewport: ``(width, height)`` viewport tuple.
    """
    vp_width, vp_height = viewport
    tag = f"{vp_width}x{vp_height}"
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": vp_width, "height": vp_height})
        try:
            await page.goto(dashboard_server)
            await expect(page.get_by_text("Hexaqueue Operator Sign In")).to_be_visible()
            await _assert_wcag_and_layout(page, f"{tag} login screen", vp_width)

            await page.get_by_label("Username").fill(
                os.environ.get("HEXAQUEUE_E2E_USER", "e2e-admin")
            )
            await page.get_by_label("Web Password / CI Token").fill(
                os.environ.get("HEXAQUEUE_E2E_PASSWORD", "e2e-secret-pass")
            )
            await page.get_by_role(
                "button", name="Sign in to Hexaqueue Dashboard"
            ).click()

            await expect(page.get_by_text("Hexaqueue Operator Console")).to_be_visible()
            await expect(page.get_by_text("wcag_audit_job")).to_be_visible()

            if vp_width < 768:
                await expect(page.locator(".q-table__grid-content")).to_be_visible()
            elif vp_width < 1024:
                await expect(
                    page.get_by_role("columnheader", name="Name")
                ).to_be_visible()
                await expect(page.locator("th", has_text="Owner")).to_be_hidden()
            else:
                await expect(
                    page.get_by_role("columnheader", name="Run ID")
                ).to_be_visible()
                await expect(
                    page.get_by_role("columnheader", name="Owner")
                ).to_be_visible()

            await _assert_wcag_and_layout(page, f"{tag} Jobs view", vp_width)

            for btn_name, expected_heading, exact in (
                ("Switch to Runs and DAG view", "Runs & DAG Tree", False),
                ("Switch to Active Nodes and Topology view", "Cluster Topology", True),
                ("Switch to History Explorer view", "History Explorer", True),
                (
                    "Switch to Fair-Share and Quotas view",
                    "Fair-Share & OCI Pool Quotas",
                    False,
                ),
                (
                    "Switch to Collateral and Quarantine view",
                    "Collateral & Quarantine",
                    True,
                ),
            ):
                await page.get_by_role("button", name=btn_name).click()
                await expect(
                    page.get_by_text(expected_heading, exact=exact).last
                ).to_be_visible()
                if expected_heading == "History Explorer":
                    timeline_btn = page.get_by_role(
                        "button", name="Explore activity timeline Gantt"
                    )
                    if vp_width < 640:
                        await expect(timeline_btn).to_be_hidden()
                    else:
                        await expect(timeline_btn).to_be_visible()
                await _assert_wcag_and_layout(
                    page, f"{tag} {expected_heading}", vp_width
                )

            await page.get_by_role("button", name="Switch to Jobs view").click()
            await expect(page.get_by_text("wcag_audit_job")).to_be_visible()
            if vp_width < 768:
                await page.wait_for_function(
                    "() => document.querySelectorAll('.hq-responsive-table:not(.q-table--grid)').length === 0"
                )
            await page.get_by_role("button", name="Inspect job a11y-job-1").click()
            await page.mouse.move(0, 0)
            await expect(page.get_by_text("Scheduler Explainability")).to_be_visible()
            await _wait_for_ui_settle(page, ".q-dialog .q-card")
            drawer_card = page.locator(".q-dialog .q-card").last
            await expect(drawer_card).to_be_visible()
            drawer_box = await drawer_card.bounding_box()
            assert drawer_box is not None, "Expected visible drawer card bounding box"
            max_drawer_w = vp_width + 1 if vp_width < 640 else 525
            assert drawer_box["width"] <= max_drawer_w, (
                f"{tag} slide-over drawer wider than {max_drawer_w}px: {drawer_box}"
            )
            assert (
                drawer_box["x"] >= -1
                and drawer_box["x"] + drawer_box["width"] <= vp_width + 1
            ), f"{tag} slide-over drawer clipped horizontally: {drawer_box}"
            await _assert_wcag_and_layout(
                page, f"{tag} Job Inspection Drawer", vp_width
            )
        finally:
            await browser.close()


async def _run_dashboard_wcag_checks(page: Page, dashboard_server: str) -> None:
    """Execute end-to-end WCAG 2.1 AA accessibility checks across all dashboard views."""
    await page.goto(dashboard_server)
    await expect(page.get_by_text("Hexaqueue Operator Sign In")).to_be_visible()

    # 1. Audit unauthenticated login card
    login_violations = await run_axe_scan(page)
    critical_login = [
        v for v in login_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_login_count = len(critical_login)
    assert crit_login_count == 0, (
        f"Accessibility violations on login screen: {critical_login}"
    )

    # 2. Authenticate via the NiceGUI login form and audit operator console
    await page.get_by_label("Username").fill("e2e-admin")
    await page.get_by_label("Web Password / CI Token").fill("e2e-secret-pass")
    await page.get_by_role("button", name="Sign in to Hexaqueue Dashboard").click()

    await expect(page.get_by_text("Hexaqueue Operator Console")).to_be_visible()
    await expect(page.locator("#hq-live-badge")).to_be_visible()
    await expect(page.locator("#hq-live-text")).to_contain_text("Connected")
    await expect(page.get_by_text("wcag_audit_job")).to_be_visible()
    await expect(page.get_by_role("columnheader", name="Run ID")).to_be_visible()
    await expect(page.get_by_role("columnheader", name="Owner")).to_be_visible()

    console_violations = await run_axe_scan(page)
    critical_console = [
        v for v in console_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_console_count = len(critical_console)
    assert crit_console_count == 0, (
        f"Accessibility violations on operator console: {critical_console}"
    )

    # 2b. Switch to Runs & DAG view and audit under WCAG 2.1 AA
    await page.get_by_role("button", name="Switch to Runs and DAG view").click()
    await expect(page.get_by_text("Runs & DAG Tree")).to_be_visible()

    runs_violations = await run_axe_scan(page)
    critical_runs = [
        v for v in runs_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_runs_count = len(critical_runs)
    assert crit_runs_count == 0, (
        f"Accessibility violations on Runs & DAG view: {critical_runs}"
    )

    # 2c. Switch to Active Nodes & Topology view and audit under WCAG 2.1 AA
    await page.get_by_role(
        "button", name="Switch to Active Nodes and Topology view"
    ).click()
    await expect(page.get_by_text("Cluster Topology", exact=True)).to_be_visible()
    await expect(
        page.get_by_role("img", name="Hexaqueue cluster topology diagram")
    ).to_be_visible()

    nodes_violations = await run_axe_scan(page)
    critical_nodes = [
        v for v in nodes_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_nodes_count = len(critical_nodes)
    assert crit_nodes_count == 0, (
        f"Accessibility violations on Active Nodes & Topology view: {critical_nodes}"
    )

    # 2d. Switch to History Explorer view and audit under WCAG 2.1 AA
    await page.get_by_role("button", name="Switch to History Explorer view").click()
    await expect(page.get_by_text("History Explorer", exact=True).last).to_be_visible()

    history_violations = await run_axe_scan(page)
    critical_history = [
        v for v in history_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_history_count = len(critical_history)
    assert crit_history_count == 0, (
        f"Accessibility violations on History Explorer view: {critical_history}"
    )

    # 2e. Switch to Fair-Share & Quotas view and audit under WCAG 2.1 AA
    await page.get_by_role(
        "button", name="Switch to Fair-Share and Quotas view"
    ).click()
    await expect(page.get_by_text("Fair-Share & OCI Pool Quotas")).to_be_visible()
    await expect(page.get_by_text("Elastic Burst Pools")).to_be_visible()

    fairshare_violations = await run_axe_scan(page)
    critical_fairshare = [
        v for v in fairshare_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_fairshare_count = len(critical_fairshare)
    assert crit_fairshare_count == 0, (
        f"Accessibility violations on Fair-Share view: {critical_fairshare}"
    )

    # 2e2. Switch to Collateral & Quarantine view and audit under WCAG 2.1 AA
    await page.get_by_role(
        "button", name="Switch to Collateral and Quarantine view"
    ).click()
    await expect(
        page.get_by_text("Collateral & Quarantine", exact=True)
    ).to_be_visible()

    collateral_violations = await run_axe_scan(page)
    critical_collateral = [
        v for v in collateral_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_collateral_count = len(critical_collateral)
    assert crit_collateral_count == 0, (
        f"Accessibility violations on Collateral & Quarantine view: {critical_collateral}"
    )

    # 2f. Open Operator Profile modal, audit it, then open Change Password modal
    await page.get_by_role("button", name="Open operator profile").click()
    await expect(page.get_by_text("Operator Profile")).to_be_visible()
    await _wait_for_ui_settle(page, ".q-dialog .q-card")

    profile_violations = await run_axe_scan(page)
    critical_profile = [
        v for v in profile_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_profile_count = len(critical_profile)
    assert crit_profile_count == 0, (
        f"Accessibility violations in Operator Profile modal: {critical_profile}"
    )

    await page.get_by_role("button", name="Change password").click()
    await expect(page.get_by_text("Update Password")).to_be_visible()
    await _wait_for_ui_settle(page, ".q-dialog .q-card")

    pw_violations = await run_axe_scan(page)
    critical_pw = [
        v for v in pw_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_pw_count = len(critical_pw)
    assert crit_pw_count == 0, (
        f"Accessibility violations in Change Password modal: {critical_pw}"
    )
    await page.get_by_role("button", name="Cancel password change").click()
    await expect(page.get_by_text("Update Password")).to_be_hidden()

    await page.get_by_role("button", name="Switch to Jobs view").click()
    await expect(page.get_by_text("wcag_audit_job")).to_be_visible()
    await expect(page.get_by_role("columnheader", name="Run ID")).to_be_visible()
    await expect(page.get_by_role("columnheader", name="Owner")).to_be_visible()

    # 3. Open the Job Inspection Drawer and audit under WCAG 2.1 AA
    await page.get_by_role("button", name="Inspect job a11y-job-1").click()
    await page.mouse.move(0, 0)
    await expect(page.get_by_text("Scheduler Explainability")).to_be_visible()
    await expect(page.get_by_text("Execution Logs")).to_be_visible()
    await _wait_for_ui_settle(page, ".q-dialog .q-card")

    drawer_violations = await run_axe_scan(page)
    critical_drawer = [
        v for v in drawer_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_drawer_count = len(critical_drawer)
    assert crit_drawer_count == 0, (
        f"Accessibility violations in inspection drawer: {critical_drawer}"
    )

    # 3b. Open Cancel Job + Downstream Dependents dialog on grouped parent job and audit
    await page.get_by_role("button", name="Close inspection drawer").click()
    await expect(page.get_by_text("Scheduler Explainability")).to_be_hidden()
    await page.get_by_role("button", name="Inspect job a11y-job-2a").click()
    await page.mouse.move(0, 0)
    await expect(page.get_by_role("button", name="Kill inspected job")).to_be_visible()
    await _wait_for_ui_settle(page, ".q-dialog .q-card")
    await page.get_by_role("button", name="Kill inspected job").click()
    await expect(page.get_by_text("Cancel Job a11y-job-2a?")).to_be_visible()
    await _wait_for_ui_settle(page, ".q-dialog .q-card")

    cancel_job_violations = await run_axe_scan(page)
    critical_cancel_job = [
        v for v in cancel_job_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_cancel_job_count = len(critical_cancel_job)
    assert crit_cancel_job_count == 0, (
        f"Accessibility violations in Cancel Job cascade dialog: {critical_cancel_job}"
    )
    await page.get_by_role("button", name="Dismiss cancel job dialog").click()
    await expect(page.get_by_text("Cancel Job a11y-job-2a?")).to_be_hidden()

    # 4. Expand grouped run in Runs & DAG view, inspect Group Drawer & Cancel Group dialog
    await page.get_by_role("button", name="Switch to Runs and DAG view").click()
    await expect(page.get_by_text("a11y-grouped-run")).to_be_visible()
    grouped_row = (
        page.locator(".q-tree__node").filter(has_text="a11y-grouped-run").first
    )
    await grouped_row.locator(".q-tree__arrow").click()
    group_label = page.get_by_text("packages — 0/2 jobs")
    await expect(group_label).to_be_visible()
    await group_label.click()
    await page.mouse.move(0, 0)
    await expect(page.get_by_text("Group: packages", exact=True)).to_be_visible()
    await _wait_for_ui_settle(page, ".q-dialog .q-card")

    group_drawer_violations = await run_axe_scan(page)
    critical_group_drawer = [
        v for v in group_drawer_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_group_drawer_count = len(critical_group_drawer)
    assert crit_group_drawer_count == 0, (
        f"Accessibility violations in Group Inspection Drawer: {critical_group_drawer}"
    )

    await page.get_by_role("button", name="Cancel group packages").click()
    await expect(page.get_by_text("Cancel Group packages?")).to_be_visible()
    await _wait_for_ui_settle(page, ".q-dialog .q-card")

    cancel_group_violations = await run_axe_scan(page)
    critical_cancel_group = [
        v for v in cancel_group_violations if v.get("impact") in ("critical", "serious")
    ]
    crit_cancel_group_count = len(critical_cancel_group)
    assert crit_cancel_group_count == 0, (
        f"Accessibility violations in Cancel Group dialog: {critical_cancel_group}"
    )
    await page.get_by_role("button", name="Dismiss cancel group dialog").click()
    await expect(page.get_by_text("Cancel Group packages?")).to_be_hidden()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_dashboard_pwa_manifest_and_service_worker(
    dashboard_server: str,
) -> None:
    """Verify dashboard PWA manifest, icon assets, and pass-through service worker."""
    base_url = dashboard_server.removesuffix("/dashboard/ui")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page()
        try:
            manifest_resp = await page.request.get(
                f"{base_url}/dashboard/manifest.webmanifest"
            )
            assert manifest_resp.status == 200
            assert "application/manifest+json" in manifest_resp.headers.get(
                "content-type", ""
            )
            manifest = await manifest_resp.json()
            assert manifest["name"] == "Hexaqueue Operator Console"
            assert manifest["short_name"] == "Hexaqueue"
            assert manifest["start_url"] == "/dashboard/ui"
            assert manifest["scope"] == "/dashboard/"
            assert manifest["display"] == "standalone"
            assert len(manifest["icons"]) >= 1
            for icon in manifest["icons"]:
                icon_resp = await page.request.get(f"{base_url}{icon['src']}")
                assert icon_resp.status == 200

            sw_resp = await page.request.get(f"{base_url}/dashboard/sw.js")
            assert sw_resp.status == 200
            assert "javascript" in sw_resp.headers.get("content-type", "")

            await page.goto(dashboard_server)
            await expect(page.get_by_text("Hexaqueue Operator Sign In")).to_be_visible()
            sw_active = await page.evaluate(
                "async () => { const reg = await navigator.serviceWorker.ready; return Boolean(reg && reg.active); }"
            )
            assert sw_active is True
        finally:
            await browser.close()
