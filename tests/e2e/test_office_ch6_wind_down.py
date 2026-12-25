"""Office Demo Chapter 6 — End-of-Day Wind-Down (bob & frank).

Notes/Architectural Intent:
    Demonstrates the ``CLI -> Dashboard`` wind-down flow: all office workers
    start online, Frank disconnects ``frank-laptop``, Bob confirms the cluster
    is idle via CLI and Dashboard **Active Nodes & Topology**, and verifies
    clean scale-down state at end of day.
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
_OUTPUT_NAME = "hexaqueue-office-ch6-wind-down"


@pytest.mark.demo
def test_office_ch6_wind_down(
    office_stack: tuple[str, str, Path],
    tmp_path: Path,
) -> None:
    """Run Chapter 6 (End-of-Day Wind-Down) in synchronized split view.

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
        pool.start_many(["frank-laptop", "fe-pool-01", "be-pool-01", "cloud-shared-01"])
        for worker_id in (
            "frank-laptop",
            "fe-pool-01",
            "be-pool-01",
            "cloud-shared-01",
        ):
            wait_for_node(server_url, worker_id)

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
                title="Ch 6 · End-of-Day Wind-Down (bob & frank)",
                split_ratio=(60, 40),
                record_mode=record_mode,
            )
            try:
                narrator.open()
                ui = narrator.ui_frame

                login_as(narrator, "bob", OFFICE_PASSWORD)
                narrator.click(
                    ui.get_by_role(
                        "button", name="Switch to Active Nodes and Topology view"
                    ),
                    caption="All office nodes are online before end-of-day wind-down",
                )
                expect(
                    ui.get_by_role("cell", name="frank-laptop", exact=True)
                ).to_be_visible(timeout=15000)

                narrator.step("Frank disconnects frank-laptop for the evening")
                pool.stop("frank-laptop")

                narrator.step(
                    "Bob confirms active cluster status via CLI before maintenance"
                )
                res_nodes = narrator.run_command(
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
                assert res_nodes.exit_code == 0
                assert "cloud-shared-01" in res_nodes.stdout
                assert "fe-pool-01" in res_nodes.stdout
                assert "be-pool-01" in res_nodes.stdout

                res_stat = narrator.run_command(
                    ["stat", "--url", server_url, "--user", "bob", "--admin"],
                    env=cli_env,
                )
                assert res_stat.exit_code == 0

                narrator.finish()
            finally:
                context.close()
                browser.close()
