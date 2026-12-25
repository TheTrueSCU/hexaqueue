"""Standalone split-view demo: CLI authentication and session lifecycle.

Notes/Architectural Intent:
    Focused onboarding clip outside the office narrative demonstrating the
    end-to-end authentication handshake against ``hexaqueue-server``:
    1. Unauthenticated CLI request fails with no results.
    2. Dashboard **Operator Profile** shows no active CLI sessions.
    3. ``hq auth login --url <controller_url>`` authenticates directly against
       the cluster and persists ``controller_url`` in ``contexts.toml``.
    4. Dashboard **Operator Profile** displays the new active CLI session.
    5. Subsequent CLI commands return live results with no ``--url`` flag.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from hexaqual.adapters.testing import SplitViewNarrator
from playwright.sync_api import expect, sync_playwright

from hexaqueue_cli.main import app
from tests.e2e.dashboard_helpers import login_as
from tests.e2e.office_seed import OFFICE_PASSWORD

_DEMO_OUTPUT_DIR = Path("docs/assets/demos")
_OUTPUT_NAME = "hexaqueue-cli-auth-lifecycle"


@pytest.mark.demo
def test_cli_auth_lifecycle_demo(
    office_stack: tuple[str, str, Path],
    tmp_path: Path,
) -> None:
    """Verify unauthenticated CLI -> empty Profile -> login -> live session -> results.

    Args:
        office_stack: Module-scoped ``(server_url, dashboard_ui_url, db_path)`` fixture.
        tmp_path: Pytest temporary directory for isolated ``contexts.toml``.
    """
    server_url, dashboard_ui_url, _db_path = office_stack
    record_mode = os.environ.get("RECORD_DEMO") == "1"
    cli_env = {
        **os.environ,
        "HEXAQUEUE_CONTEXTS_FILE": str(tmp_path / "contexts.toml"),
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
            title="CLI Authentication & Session Lifecycle",
            split_ratio=(55, 45),
            record_mode=record_mode,
        )
        try:
            # --8<-- [start:cli-auth-demo]
            narrator.open()
            ui = narrator.ui_frame

            narrator.step("1. Unauthenticated CLI command fails before login")
            res_unauth = narrator.run_command(["team", "list"], env=cli_env)
            assert res_unauth.exit_code != 0

            login_as(narrator, "frank", OFFICE_PASSWORD)
            narrator.click(
                ui.get_by_role("button", name="Open operator profile"),
                caption="2. Dashboard Profile shows no active CLI sessions yet",
            )
            expect(ui.get_by_text("No active CLI/workstation sessions")).to_be_visible(
                timeout=10000
            )
            narrator.click(ui.get_by_role("button", name="Close operator profile"))

            narrator.step("3. Authenticate CLI directly against the cluster")
            res_login = narrator.run_command(
                ["auth", "login", "--url", server_url, "--user", "frank"],
                env=cli_env,
                input=f"{OFFICE_PASSWORD}\n",
            )
            assert res_login.exit_code == 0, res_login.stdout

            narrator.click(
                ui.get_by_role("button", name="Open operator profile"),
                caption="4. New active CLI session appears in Dashboard Profile",
            )
            expect(ui.get_by_text("No active CLI/workstation sessions")).to_have_count(
                0
            )
            expect(ui.get_by_text("Authenticated Workstations")).to_be_visible(
                timeout=10000
            )
            narrator.click(ui.get_by_role("button", name="Close operator profile"))

            narrator.step("5. Re-run CLI command with no --url flag — returns results")
            res_teams = narrator.run_command(["team", "list"], env=cli_env)
            assert res_teams.exit_code == 0, res_teams.stdout
            assert "frontend" in res_teams.stdout

            narrator.finish()
            # --8<-- [end:cli-auth-demo]
        finally:
            context.close()
            browser.close()
