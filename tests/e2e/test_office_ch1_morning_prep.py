"""Office Demo Chapter 1 — Morning Prep (bob, IT / platform admin).

Notes/Architectural Intent:
    Demonstrates the ``CLI -> Dashboard`` cross-surface flow: Bob verifies the
    baseline cluster nodes, live-joins ``fe-pool-01`` (``TEAM`` / ``frontend``),
    confirms the new worker appears in both the CLI and Dashboard Topology, and
    inspects the pre-seeded ``QUARANTINED`` bundle from last night's backend run.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from hexaqual.adapters.testing import SplitViewNarrator
from playwright.sync_api import expect, sync_playwright

from hexaqueue_cli.main import app
from tests.e2e.conftest import E2E_ADMIN_TOKEN, E2E_JOIN_TOKEN
from tests.e2e.dashboard_helpers import login_as, wait_for_node
from tests.e2e.office_seed import OFFICE_PASSWORD, ThreadedWorkerPool

_DEMO_OUTPUT_DIR = Path("docs/assets/demos")
_OUTPUT_NAME = "hexaqueue-office-ch1-morning-prep"


@pytest.mark.demo
def test_office_ch1_morning_prep(
    office_stack: tuple[str, str, Path],
    tmp_path: Path,
) -> None:
    """Run Chapter 1 (Morning Prep) with synchronized CLI and Dashboard panes.

    Args:
        office_stack: Module-scoped ``(server_url, dashboard_ui_url, db_path)`` fixture.
        tmp_path: Pytest temporary directory for simulated worker scratch space.
    """
    server_url, dashboard_ui_url, _db_path = office_stack
    record_mode = os.environ.get("RECORD_DEMO") == "1"
    cli_env = {
        **os.environ,
        "HEXAQUEUE_ADMIN_TOKEN": E2E_ADMIN_TOKEN,
        "COLUMNS": "140",
    }

    with ThreadedWorkerPool(
        controller_url=server_url,
        join_token=E2E_JOIN_TOKEN,
        scratch_root=tmp_path / "workers",
    ) as pool:
        pool.start_many(["be-pool-01", "cloud-shared-01"])
        wait_for_node(server_url, "be-pool-01")
        wait_for_node(server_url, "cloud-shared-01")

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context_kwargs: dict[str, object] = {
                "viewport": {"width": 1440, "height": 810}
            }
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
                title="Ch 1 · Morning Prep (bob — Platform Admin)",
                split_ratio=(60, 40),
                record_mode=record_mode,
            )
            try:
                narrator.open()
                narrator.step("Morning prep: Bob checks baseline cluster nodes")
                res_before = narrator.run_command(
                    [
                        "nodes",
                        "--url",
                        server_url,
                        "--user",
                        "bob",
                        "--admin",
                        "--format",
                        "json",
                    ],
                    env=cli_env,
                )
                assert res_before.exit_code == 0
                assert "be-pool-01" in res_before.stdout
                assert "cloud-shared-01" in res_before.stdout

                login_as(narrator, "bob", OFFICE_PASSWORD)

                narrator.click(
                    narrator.ui_frame.get_by_role(
                        "button", name="Switch to Active Nodes and Topology view"
                    ),
                    caption="Opening Active Nodes & Topology before joining fe-pool-01",
                )
                expect(
                    narrator.ui_frame.get_by_role("cell", name="be-pool-01", exact=True)
                ).to_be_visible(timeout=15000)

                narrator.step("Bob brings the frontend TEAM worker fe-pool-01 online")
                pool.start("fe-pool-01")
                wait_for_node(server_url, "fe-pool-01")

                res_after = narrator.run_command(
                    [
                        "nodes",
                        "--url",
                        server_url,
                        "--user",
                        "bob",
                        "--admin",
                        "--format",
                        "json",
                    ],
                    env=cli_env,
                )
                assert res_after.exit_code == 0
                assert "fe-pool-01" in res_after.stdout

                expect(
                    narrator.ui_frame.get_by_role("cell", name="fe-pool-01", exact=True)
                ).to_be_visible(timeout=15000)

                narrator.click(
                    narrator.ui_frame.get_by_role(
                        "button", name="Switch to Collateral and Quarantine view"
                    ),
                    caption="Checking overnight quarantined bundle in Collateral & Quarantine",
                )
                expect(
                    narrator.ui_frame.get_by_text("suspicious-fixture-dump.tar.gz")
                ).to_be_visible(timeout=15000)
                expect(
                    narrator.ui_frame.get_by_text("QUARANTINED", exact=True).first
                ).to_be_visible(timeout=10000)

                narrator.finish()
            finally:
                context.close()
                browser.close()
