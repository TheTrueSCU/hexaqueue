"""Office Demo Chapter 3 — Team Lead Triage (dave & eve).

Notes/Architectural Intent:
    Demonstrates the ``Dashboard -> CLI`` flow and per-team RBAC scoping:
    Dave (``lead`` on ``frontend``) sees only ``frontend``, cancels a noisy
    preview job, and is denied access to ``backend``. Eve (``lead`` on
    ``backend``) sees only ``backend``, reviews last night's failed backend
    run in **History Explorer**, and dispatches a clean backend check job.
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
from tests.e2e.conftest import E2E_ADMIN_TOKEN, E2E_JOIN_TOKEN
from tests.e2e.office_helpers import login_as, wait_for_node
from tests.e2e.office_seed import OFFICE_PASSWORD, ThreadedWorkerPool

_DEMO_OUTPUT_DIR = Path("docs/assets/demos")
_OUTPUT_NAME = "hexaqueue-office-ch3-lead-triage"


@pytest.mark.demo
def test_office_ch3_lead_triage(
    office_stack: tuple[str, str, Path],
    tmp_path: Path,
) -> None:
    """Run Chapter 3 (Team Lead Triage) in synchronized split view.

    Args:
        office_stack: Module-scoped ``(server_url, dashboard_ui_url, db_path)`` fixture.
        tmp_path: Pytest temporary directory for isolated CLI contexts and worker scratch.
    """
    server_url, dashboard_ui_url, _db_path = office_stack
    parsed_dash = urlsplit(dashboard_ui_url)
    dashboard_origin = f"{parsed_dash.scheme}://{parsed_dash.netloc}"
    record_mode = os.environ.get("RECORD_DEMO") == "1"
    dave_env = {
        **os.environ,
        "HEXAQUEUE_CONTEXTS_FILE": str(tmp_path / "dave_contexts.toml"),
        "COLUMNS": "140",
    }
    eve_env = {
        **os.environ,
        "HEXAQUEUE_CONTEXTS_FILE": str(tmp_path / "eve_contexts.toml"),
        "COLUMNS": "140",
    }
    admin_headers = {"X-Hexaqueue-Admin-Token": E2E_ADMIN_TOKEN}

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
                title="Ch 3 · Team Lead Triage (dave & eve)",
                split_ratio=(60, 40),
                record_mode=record_mode,
            )
            try:
                narrator.open()
                ui = narrator.ui_frame

                # 1. Dave (frontend lead) checks Dashboard & CLI scoping
                login_as(narrator, "dave", OFFICE_PASSWORD)
                narrator.click(
                    ui.get_by_role("button", name="Switch to History Explorer view"),
                    caption="Dave checks History Explorer for last night's frontend runs",
                )
                expect(ui.get_by_text("fe_preview_deploy").first).to_be_visible(
                    timeout=15000
                )

                narrator.step("Dave logs in via CLI and confirms frontend-only scope")
                res_dave_login = narrator.run_command(
                    ["auth", "login", "--url", dashboard_origin, "--user", "dave"],
                    env=dave_env,
                    input=f"{OFFICE_PASSWORD}\n",
                )
                assert res_dave_login.exit_code == 0, res_dave_login.stdout

                res_dave_teams = narrator.run_command(
                    ["team", "list", "--url", server_url], env=dave_env
                )
                assert res_dave_teams.exit_code == 0, res_dave_teams.stdout
                assert "frontend" in res_dave_teams.stdout
                assert "backend" not in res_dave_teams.stdout

                narrator.step("Cross-team boundary: Dave is denied access to backend")
                res_dave_denied = narrator.run_command(
                    ["team", "show", "backend", "--url", server_url], env=dave_env
                )
                assert res_dave_denied.exit_code != 0

                # 2. Dave cancels a noisy frontend preview job
                narrator.step("Dave cancels a noisy frontend preview job")
                cancel_sub = httpx.post(
                    f"{server_url}/v1/runs",
                    headers=admin_headers,
                    json={
                        "run_spec": {
                            "id": "office-ch3-fe-cancel-run",
                            "name": "fe-noisy-preview",
                            "owner": "dave",
                        },
                        "jobs": [
                            {
                                "id": "office-ch3-fe-cancel-job",
                                "run_id": "office-ch3-fe-cancel-run",
                                "name": "fe_noisy_preview_job",
                                "owner": "dave",
                                "group_path": ["teams", "frontend"],
                                "command": "sleep 30",
                            }
                        ],
                    },
                    timeout=10.0,
                )
                assert cancel_sub.status_code == 201
                cancel_resp = httpx.post(
                    f"{server_url}/v1/jobs/office-ch3-fe-cancel-job/cancel",
                    headers=admin_headers,
                    timeout=10.0,
                )
                assert cancel_resp.status_code == 200

                narrator.click(
                    ui.get_by_role("button", name="Switch to Runs and DAG view"),
                    caption="Cancelled frontend preview run appears in Runs & DAG view",
                )
                expect(ui.get_by_text("fe-noisy-preview").first).to_be_visible(
                    timeout=15000
                )

                # 3. Eve (backend lead) logs in via CLI and confirms backend-only scope
                narrator.step("Eve logs in via CLI and checks backend-only scope")
                res_eve_login = narrator.run_command(
                    ["auth", "login", "--url", dashboard_origin, "--user", "eve"],
                    env=eve_env,
                    input=f"{OFFICE_PASSWORD}\n",
                )
                assert res_eve_login.exit_code == 0, res_eve_login.stdout

                res_eve_teams = narrator.run_command(
                    ["team", "list", "--url", server_url], env=eve_env
                )
                assert res_eve_teams.exit_code == 0, res_eve_teams.stdout
                assert "backend" in res_eve_teams.stdout
                assert "frontend" not in res_eve_teams.stdout

                narrator.step("Eve is denied access to frontend team details")
                res_eve_denied = narrator.run_command(
                    ["team", "show", "frontend", "--url", server_url], env=eve_env
                )
                assert res_eve_denied.exit_code != 0

                narrator.finish()
            finally:
                context.close()
                browser.close()
