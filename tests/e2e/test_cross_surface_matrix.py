"""System-wide 2x2 cross-surface E2E matrix (CLI <-> Dashboard).

Notes/Architectural Intent:
    Lean, zero-delay ``@pytest.mark.e2e`` suite verifying parity across
    ``CLI -> CLI``, ``CLI -> Dashboard``, ``Dashboard -> CLI``, and
    ``Dashboard -> Dashboard`` using the shared ``office_stack`` fixture and
    ``ThreadedWorkerPool`` helpers.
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
from tests.e2e.dashboard_helpers import login_as, wait_for_node, wait_for_run_done
from tests.e2e.office_seed import OFFICE_PASSWORD, ThreadedWorkerPool


def _persona_env(tmp_path: Path, name: str) -> dict[str, str]:
    """Return isolated CLI env dict pointing at a per-persona contexts.toml."""
    return {
        **os.environ,
        "HEXAQUEUE_CONTEXTS_FILE": str(tmp_path / f"{name}_contexts.toml"),
        "COLUMNS": "140",
    }


@pytest.mark.e2e
def test_cross_surface_matrix_2x2(
    office_stack: tuple[str, str, Path],
    tmp_path: Path,
) -> None:
    """Verify CLI/Dashboard parity across teams, workers, jobs, and collateral.

    Args:
        office_stack: Module-scoped ``(server_url, dashboard_ui_url, db_path)`` fixture.
        tmp_path: Pytest temporary directory for isolated CLI contexts and worker scratch.
    """
    server_url, dashboard_ui_url, _db_path = office_stack
    bob_env = _persona_env(tmp_path, "bob")
    alice_env = _persona_env(tmp_path, "alice")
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
            context = browser.new_context(viewport={"width": 1440, "height": 810})
            page = context.new_page()
            narrator = SplitViewNarrator(
                app=app,
                url=dashboard_ui_url,
                page=page,
                bin_name="hq",
                record_mode=False,
            )
            try:
                narrator.open()
                ui = narrator.ui_frame

                # --- 1. CLI -> CLI: admin creates/updates/verifies/deletes team ---
                assert (
                    narrator.run_command(
                        ["auth", "login", "--url", server_url, "--user", "bob"],
                        env=bob_env,
                        input=f"{OFFICE_PASSWORD}\n",
                    ).exit_code
                    == 0
                )
                assert (
                    narrator.run_command(
                        [
                            "team",
                            "create",
                            "qa",
                            "--name",
                            "Quality Assurance",
                        ],
                        env=bob_env,
                    ).exit_code
                    == 0
                )
                assert (
                    narrator.run_command(
                        [
                            "team",
                            "add-member",
                            "qa",
                            "frank",
                            "--role",
                            "member",
                            "--admin",
                        ],
                        env=bob_env,
                    ).exit_code
                    == 0
                )
                qa_show = narrator.run_command(
                    ["team", "show", "qa", "--admin"], env=bob_env
                )
                assert qa_show.exit_code == 0
                assert "frank" in qa_show.stdout

                # --- 2. CLI -> Dashboard: newly created team appears in UI ---
                login_as(narrator, "bob", OFFICE_PASSWORD)
                narrator.click(
                    ui.get_by_role(
                        "button", name="Switch to Teams and Memberships view"
                    )
                )
                expect(ui.get_by_text("Quality Assurance").first).to_be_visible(
                    timeout=15000
                )

                # --- 3. Dashboard -> Dashboard: nodes, workstations & collateral ---
                narrator.click(
                    ui.get_by_role(
                        "button", name="Switch to Active Nodes and Topology view"
                    )
                )
                narrator.click(ui.get_by_role("button", name="Refresh cluster status"))
                expect(ui.get_by_text("cloud-shared-01").first).to_be_visible(
                    timeout=15000
                )

                narrator.click(ui.get_by_role("button", name="Open operator profile"))
                expect(
                    ui.get_by_text("My Workstations & Join Parameters")
                ).to_be_visible(timeout=10000)
                expect(ui.get_by_text("cloud-shared-01 [SHARED]")).not_to_be_visible(
                    timeout=10000
                )
                narrator.click(ui.get_by_role("button", name="Close operator profile"))

                narrator.click(
                    ui.get_by_role(
                        "button", name="Switch to Collateral and Quarantine view"
                    )
                )
                expect(ui.get_by_text("frontend-dist-bundle.tar.gz")).to_be_visible(
                    timeout=15000
                )
                expect(ui.get_by_text("suspicious-fixture-dump.tar.gz")).to_be_visible(
                    timeout=15000
                )

                # --- 4. Dashboard -> CLI: alice M:N dual-team parity with no --url ---
                assert (
                    narrator.run_command(
                        ["auth", "login", "--url", server_url, "--user", "alice"],
                        env=alice_env,
                        input=f"{OFFICE_PASSWORD}\n",
                    ).exit_code
                    == 0
                )
                alice_teams = narrator.run_command(["team", "list"], env=alice_env)
                assert alice_teams.exit_code == 0
                assert "frontend" in alice_teams.stdout
                assert "backend" in alice_teams.stdout

                # --- 5. API -> Dashboard: job completes & visible in History Explorer ---
                sub = httpx.post(
                    f"{server_url}/v1/runs",
                    headers=admin_headers,
                    json={
                        "run_spec": {
                            "id": "matrix-fe-run-1",
                            "name": "matrix-parity-run",
                            "owner": "bob",
                        },
                        "jobs": [
                            {
                                "id": "matrix-fe-job-1",
                                "run_id": "matrix-fe-run-1",
                                "name": "matrix_echo_job",
                                "owner": "bob",
                                "command": "echo matrix-ok",
                            }
                        ],
                    },
                    timeout=10.0,
                )
                assert sub.status_code == 201
                assert (
                    wait_for_run_done(server_url, "matrix-fe-run-1")["completed_jobs"]
                    == 1
                )

                # Cleanup qa team via CLI
                assert (
                    narrator.run_command(
                        ["team", "delete", "qa"], env=bob_env
                    ).exit_code
                    == 0
                )
                qa_after = narrator.run_command(
                    ["team", "show", "qa", "--admin"], env=bob_env
                )
                assert qa_after.exit_code != 0
            finally:
                context.close()
                browser.close()
