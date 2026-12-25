"""Office Demo Chapter 5 — Budget & Flow Audit (carol, PM / finance liaison).

Notes/Architectural Intent:
    Demonstrates the ``Dashboard -> CLI`` read-only audit flow for ``finops``:
    Carol inspects **History Explorer** (Gantt timeline and Flow Metrics),
    verifies no mutation controls like **Create Team** are exposed, checks
    ``/v1/budget/strategy`` succeeds, and confirms ``hq team create`` is denied
    by RBAC on the CLI.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from hexaqual.adapters.testing import SplitViewNarrator
from playwright.sync_api import expect, sync_playwright

from hexaqueue_cli.main import app
from tests.e2e.conftest import E2E_ADMIN_TOKEN
from tests.e2e.dashboard_helpers import login_as
from tests.e2e.office_seed import OFFICE_PASSWORD

_DEMO_OUTPUT_DIR = Path("docs/assets/demos")
_OUTPUT_NAME = "hexaqueue-office-ch5-finops-audit"


@pytest.mark.demo
def test_office_ch5_finops_audit(
    office_stack: tuple[str, str, Path],
    tmp_path: Path,
) -> None:
    """Run Chapter 5 (Budget & Flow Audit) in synchronized split view.

    Args:
        office_stack: Module-scoped ``(server_url, dashboard_ui_url, db_path)`` fixture.
        tmp_path: Pytest temporary directory for isolated CLI contexts.
    """
    server_url, dashboard_ui_url, _db_path = office_stack
    parsed_dash = urlsplit(dashboard_ui_url)
    dashboard_origin = f"{parsed_dash.scheme}://{parsed_dash.netloc}"
    record_mode = os.environ.get("RECORD_DEMO") == "1"
    carol_env = {
        **os.environ,
        "HEXAQUEUE_CONTEXTS_FILE": str(tmp_path / "carol_contexts.toml"),
        "COLUMNS": "140",
    }

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context_kwargs: dict[str, object] = {"viewport": {"width": 1440, "height": 810}}
        if record_mode:
            _DEMO_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            context_kwargs["record_video_dir"] = str(_DEMO_OUTPUT_DIR)
            context_kwargs["record_video_size"] = {"width": 1440, "height": 810}

        context = browser.new_context(**context_kwargs)
        page = context.new_page()
        narrator = SplitViewNarrator(
            app=app,
            url=dashboard_ui_url,
            page=page,
            bin_name="hq",
            output_name=_OUTPUT_NAME,
            output_dir=_DEMO_OUTPUT_DIR,
            title="Ch 5 · Budget & Flow Audit (carol — FinOps)",
            split_ratio=(60, 40),
            record_mode=record_mode,
        )
        try:
            narrator.open()
            ui = narrator.ui_frame

            login_as(narrator, "carol", OFFICE_PASSWORD)

            narrator.click(
                ui.get_by_role("button", name="Switch to History Explorer view"),
                caption="Carol audits History Explorer — Gantt timeline & flow metrics",
            )
            narrator.click(
                ui.get_by_role("button", name="Explore activity timeline Gantt"),
                caption="Inspecting office activity Gantt timeline",
            )
            narrator.click(
                ui.get_by_role("button", name="Explore job and worker flow metrics"),
                caption="Checking queue wait and worker flow metrics",
            )
            expect(ui.get_by_text("Pending (Queue Wait) Latency")).to_be_visible(
                timeout=15000
            )

            narrator.click(
                ui.get_by_role("button", name="Switch to Teams and Memberships view"),
                caption="Verifying Carol has no Create Team mutation control",
            )
            expect(ui.get_by_role("button", name="Create Team")).to_have_count(0)

            narrator.step("Carol checks budget strategy and verifies CLI is read-only")
            budget_resp = httpx.get(
                f"{server_url}/v1/budget/strategy",
                headers={
                    "X-Hexaqueue-Admin-Token": E2E_ADMIN_TOKEN,
                    "X-Hexaqueue-Roles": "finops",
                },
                timeout=10.0,
            )
            assert budget_resp.status_code == 200

            res_login = narrator.run_command(
                ["auth", "login", "--url", dashboard_origin, "--user", "carol"],
                env=carol_env,
                input=f"{OFFICE_PASSWORD}\n",
            )
            assert res_login.exit_code == 0, res_login.stdout

            narrator.step("RBAC check: Carol is denied creating a team via CLI")
            res_denied = narrator.run_command(
                [
                    "team",
                    "create",
                    "platform",
                    "--name",
                    "Platform",
                    "--url",
                    server_url,
                ],
                env=carol_env,
            )
            assert res_denied.exit_code != 0

            narrator.finish()
        finally:
            context.close()
            browser.close()
