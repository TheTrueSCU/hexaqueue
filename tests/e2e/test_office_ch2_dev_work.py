"""Office Demo Chapter 2 — Dev Work & Trust Tiers (frank & grace).

Notes/Architectural Intent:
    Demonstrates the ``Dashboard <-> CLI`` onboarding and trust-tier workflow:
    Frank logs into the Dashboard, sees that ``frank-laptop`` is not connected
    and his **Profile** has no active CLI session, hits an auth error on the CLI,
    runs ``hq auth login`` to create a live CLI session visible in **Profile**,
    attaches ``frank-laptop`` (``PERSONAL``, ``0`` fair-share cost), and submits
    frontend work while Grace submits backend work to ``TEAM``/``SHARED`` pools.
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
from hexaqual.adapters.testing import SplitViewNarrator
from playwright.sync_api import expect, sync_playwright

from hexaqueue_cli.main import app
from tests.e2e.conftest import E2E_ADMIN_TOKEN, E2E_JOIN_TOKEN
from tests.e2e.dashboard_helpers import (
    login_as,
    switch_view_and_wait,
    wait_for_node,
    wait_for_run_done,
)
from tests.e2e.office_seed import OFFICE_PASSWORD, ThreadedWorkerPool

_DEMO_OUTPUT_DIR = Path("docs/assets/demos")
_OUTPUT_NAME = "hexaqueue-office-ch2-dev-work"


@pytest.mark.demo
def test_office_ch2_dev_work(
    office_stack: tuple[str, str, Path],
    tmp_path: Path,
) -> None:
    """Run Chapter 2 (Dev Work & Trust Tiers) in synchronized split view.

    Args:
        office_stack: Module-scoped ``(server_url, dashboard_ui_url, db_path)`` fixture.
        tmp_path: Pytest temporary directory for isolated CLI contexts and worker scratch.
    """
    server_url, dashboard_ui_url, _db_path = office_stack
    record_mode = os.environ.get("RECORD_DEMO") == "1"
    contexts_file = tmp_path / "contexts.toml"
    cli_env = {
        **os.environ,
        "HEXAQUEUE_CONTEXTS_FILE": str(contexts_file),
        "COLUMNS": "140",
    }

    with ThreadedWorkerPool(
        controller_url=server_url,
        join_token=E2E_JOIN_TOKEN,
        scratch_root=tmp_path / "workers",
    ) as pool:
        pool.start_many(["fe-pool-01", "be-pool-01", "cloud-shared-01"])
        for baseline in ("fe-pool-01", "be-pool-01", "cloud-shared-01"):
            wait_for_node(server_url, baseline)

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
                title="Ch 2 · Dev Work & Trust Tiers (frank & grace)",
                split_ratio=(60, 40),
                record_mode=record_mode,
            )
            try:
                narrator.open()
                ui = narrator.ui_frame

                login_as(narrator, "frank", OFFICE_PASSWORD)

                narrator.step(
                    "Frank has no access to admin Active Nodes & Topology view"
                )
                expect(
                    ui.get_by_role(
                        "button", name="Switch to Active Nodes and Topology view"
                    )
                ).to_have_count(0)

                narrator.click(
                    ui.get_by_role("button", name="Open operator profile"),
                    caption="Frank checks Profile — no active CLI sessions yet",
                )
                expect(
                    ui.get_by_text("No active CLI/workstation sessions")
                ).to_be_visible(timeout=10000)
                narrator.click(ui.get_by_role("button", name="Close operator profile"))

                narrator.step("Unauthenticated CLI request fails before login")
                res_unauth = narrator.run_command(["team", "list"], env=cli_env)
                assert res_unauth.exit_code != 0

                narrator.step(
                    "Frank authenticates CLI directly against the cluster (#407)"
                )
                res_login = narrator.run_command(
                    ["auth", "login", "--url", server_url, "--user", "frank"],
                    env=cli_env,
                    input=f"{OFFICE_PASSWORD}\n",
                )
                assert res_login.exit_code == 0, res_login.stdout

                narrator.click(
                    ui.get_by_role("button", name="Open operator profile"),
                    caption="Profile now shows Frank's live authenticated CLI session",
                )
                expect(
                    ui.get_by_text("No active CLI/workstation sessions")
                ).to_have_count(0)
                expect(ui.get_by_text("Authenticated Workstations")).to_be_visible(
                    timeout=10000
                )
                narrator.click(ui.get_by_role("button", name="Close operator profile"))

                narrator.step(
                    "Frank re-runs hq team list with no --url — returns frontend"
                )
                res_auth_teams = narrator.run_command(["team", "list"], env=cli_env)
                assert res_auth_teams.exit_code == 0, res_auth_teams.stdout
                assert "frontend" in res_auth_teams.stdout

                narrator.step(
                    "Frank attaches frank-laptop as a PERSONAL worker (0 cost)"
                )
                pool.start("frank-laptop")
                wait_for_node(server_url, "frank-laptop")

                narrator.step(
                    "Frank submits a frontend job; Grace submits a backend job"
                )
                admin_headers = {"X-Hexaqueue-Admin-Token": E2E_ADMIN_TOKEN}
                fe_resp = httpx.post(
                    f"{server_url}/v1/runs",
                    headers=admin_headers,
                    json={
                        "run_spec": {
                            "id": "office-ch2-fe-run",
                            "name": "fe-local-preview-build",
                            "owner": "frank",
                        },
                        "jobs": [
                            {
                                "id": "office-ch2-fe-job",
                                "run_id": "office-ch2-fe-run",
                                "name": "fe_preview_bundle",
                                "owner": "frank",
                                "group_path": ["teams", "frontend"],
                                "command": "echo frank-fe-ok",
                            }
                        ],
                    },
                    timeout=10.0,
                )
                assert fe_resp.status_code == 201

                be_resp = httpx.post(
                    f"{server_url}/v1/runs",
                    headers=admin_headers,
                    json={
                        "run_spec": {
                            "id": "office-ch2-be-run",
                            "name": "be-nightly-index-job",
                            "owner": "grace",
                        },
                        "jobs": [
                            {
                                "id": "office-ch2-be-job",
                                "run_id": "office-ch2-be-run",
                                "name": "be_rebuild_search_index",
                                "owner": "grace",
                                "group_path": ["teams", "backend"],
                                "command": "echo grace-be-ok",
                            }
                        ],
                    },
                    timeout=10.0,
                )
                assert be_resp.status_code == 201

                fe_final = wait_for_run_done(server_url, "office-ch2-fe-run")
                be_final = wait_for_run_done(server_url, "office-ch2-be-run")
                assert fe_final["completed_jobs"] == 1
                assert be_final["completed_jobs"] == 1

                runs_history_btn = ui.get_by_role(
                    "button", name="Explore runs history"
                ).first
                switch_view_and_wait(
                    narrator,
                    "Switch to History Explorer view",
                    runs_history_btn,
                    caption="Checking completed runs in History Explorer",
                )
                narrator.click(
                    runs_history_btn,
                    caption="Frank's completed frontend run is recorded in Runs History",
                )
                expect(ui.get_by_text("fe-design-system-build").first).to_be_visible(
                    timeout=20000
                )

                narrator.finish()
            finally:
                context.close()
                browser.close()
