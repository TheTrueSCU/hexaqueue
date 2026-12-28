"""Unit tests for hq node cordon/uncordon/drain/quarantine CLI commands (#234)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from hexaqueue_cli.main import app

runner = CliRunner()


@pytest.mark.parametrize("action", ["cordon", "uncordon", "drain", "quarantine"])
def test_node_control_requires_admin(action: str) -> None:
    """Verify mutating node control commands fail closed without --admin."""
    res = runner.invoke(
        app, ["node", action, "worker-01", "--url", "http://localhost:8000"]
    )
    assert res.exit_code == 1
    assert "Permission denied" in res.stdout
    assert "--admin" in res.stdout


def test_node_control_state_and_cordon_succeed() -> None:
    """Verify control-state and --admin mutating commands invoke expected REST routes."""
    fake_resp = MagicMock()
    fake_resp.json.return_value = {
        "node_id": "worker-01",
        "cordoned": True,
        "draining": False,
        "quarantined": False,
    }
    fake_resp.raise_for_status.return_value = None

    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client
    fake_client.__exit__.return_value = None
    fake_client.request.return_value = fake_resp

    with patch(
        "hexaqueue_cli.commands.node_controls.httpx.Client", return_value=fake_client
    ):
        res_state = runner.invoke(
            app,
            ["node", "control-state", "worker-01", "--url", "http://localhost:8000"],
        )
        assert res_state.exit_code == 0
        assert "cordoned=True" in res_state.stdout

        res_cordon = runner.invoke(
            app,
            [
                "node",
                "cordon",
                "worker-01",
                "--admin",
                "--url",
                "http://localhost:8000",
            ],
        )
        assert res_cordon.exit_code == 0
        assert "worker-01" in res_cordon.stdout

    assert fake_client.request.call_args_list[0].args == (
        "GET",
        "http://localhost:8000/v1/nodes/worker-01/control-state",
    )
    assert fake_client.request.call_args_list[1].args == (
        "POST",
        "http://localhost:8000/v1/nodes/worker-01/cordon",
    )
