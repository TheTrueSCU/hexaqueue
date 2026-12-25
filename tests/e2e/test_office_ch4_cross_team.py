"""Office Demo Chapter 4 — Cross-Team Balancing (alice, eng manager).

Notes/Architectural Intent:
    Demonstrates the ``Dashboard <-> CLI`` flow for M:N team memberships:
    Alice holds ``lead`` on **both** ``frontend`` and ``backend``, so she sees
    both teams in the Dashboard **Teams & Memberships** view, **Operator Profile**,
    and CLI (``hq team list`` / ``hq team show``), and monitors pool-scoped
    fair-share allocations across both teams.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from hexaqual.adapters.testing import SplitViewNarrator
from playwright.sync_api import expect, sync_playwright

from hexaqueue_cli.main import app
from tests.e2e.conftest import E2E_JOIN_TOKEN
from tests.e2e.dashboard_helpers import login_as, wait_for_node
from tests.e2e.office_seed import OFFICE_PASSWORD, ThreadedWorkerPool

_DEMO_OUTPUT_DIR = Path("docs/assets/demos")
_OUTPUT_NAME = "hexaqueue-office-ch4-cross-team"


@pytest.mark.demo
def test_office_ch4_cross_team(
    office_stack: tuple[str, str, Path],
    tmp_path: Path,
) -> None:
    """Run Chapter 4 (Cross-Team Balancing) in synchronized split view.

    Args:
        office_stack: Module-scoped ``(server_url, dashboard_ui_url, db_path)`` fixture.
        tmp_path: Pytest temporary directory for isolated CLI contexts and worker scratch.
    """
    server_url, dashboard_ui_url, _db_path = office_stack
    parsed_dash = urlsplit(dashboard_ui_url)
    dashboard_origin = f"{parsed_dash.scheme}://{parsed_dash.netloc}"
    record_mode = os.environ.get("RECORD_DEMO") == "1"
    alice_env = {
        **os.environ,
        "HEXAQUEUE_CONTEXTS_FILE": str(tmp_path / "alice_contexts.toml"),
        "COLUMNS": "140",
    }

    with ThreadedWorkerPool(
        controller_url=server_url,
        join_token=E2E_JOIN_TOKEN,
        scratch_root=tmp_path / "workers",
    ) as pool:
        pool.start_many(["fe-pool-01", "be-pool-01", "cloud-shared-01"])
        for worker_id in ("fe-pool-01", "be-pool-01", "cloud-shared-01"):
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
                title="Ch 4 · Cross-Team Balancing (alice — Eng Manager)",
                split_ratio=(60, 40),
                record_mode=record_mode,
            )
            try:
                narrator.open()
                ui = narrator.ui_frame

                login_as(narrator, "alice", OFFICE_PASSWORD)

                narrator.click(
                    ui.get_by_role("button", name="Open operator profile"),
                    caption="Alice checks Profile — dual-team lead on frontend & backend",
                )
                expect(ui.get_by_text("frontend").first).to_be_visible(timeout=10000)
                expect(ui.get_by_text("backend").first).to_be_visible(timeout=10000)
                narrator.click(ui.get_by_role("button", name="Close operator profile"))

                narrator.step("Alice logs in via CLI and inspects both teams")
                res_login = narrator.run_command(
                    ["auth", "login", "--url", dashboard_origin, "--user", "alice"],
                    env=alice_env,
                    input=f"{OFFICE_PASSWORD}\n",
                )
                assert res_login.exit_code == 0, res_login.stdout

                res_teams = narrator.run_command(
                    ["team", "list", "--url", server_url], env=alice_env
                )
                assert res_teams.exit_code == 0, res_teams.stdout
                assert "frontend" in res_teams.stdout
                assert "backend" in res_teams.stdout

                res_fe = narrator.run_command(
                    ["team", "show", "frontend", "--url", server_url], env=alice_env
                )
                assert res_fe.exit_code == 0, res_fe.stdout
                assert "dave" in res_fe.stdout
                assert "frank" in res_fe.stdout

                res_be = narrator.run_command(
                    ["team", "show", "backend", "--url", server_url], env=alice_env
                )
                assert res_be.exit_code == 0, res_be.stdout
                assert "eve" in res_be.stdout
                assert "grace" in res_be.stdout

                narrator.click(
                    ui.get_by_role(
                        "button", name="Switch to Teams and Memberships view"
                    ),
                    caption="Alice views both teams in Dashboard Teams & Memberships",
                )
                expect(ui.get_by_text("frontend").first).to_be_visible(timeout=15000)
                expect(ui.get_by_text("backend").first).to_be_visible(timeout=15000)

                narrator.finish()
            finally:
                context.close()
                browser.close()
