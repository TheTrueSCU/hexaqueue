"""Unit tests for hq team CLI subcommands (#383)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from hexaqueue_cli.main import app

runner = CliRunner()


def _mock_response(payload: object, status_code: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.is_error = status_code >= 400
    resp.json.return_value = payload
    resp.text = str(payload)
    return resp


def test_team_cli_crud_commands() -> None:
    """Verify hq team list/show/create/add-member/remove-member/delete commands."""
    with (
        patch("httpx.get") as mock_get,
        patch("httpx.post") as mock_post,
        patch("httpx.put") as mock_put,
        patch("httpx.delete") as mock_delete,
    ):
        mock_get.return_value = _mock_response(
            [{"team_id": "platform", "name": "Platform", "description": "Core"}]
        )
        res_list = runner.invoke(app, ["team", "list", "--url", "http://ctrl:8000"])
        assert res_list.exit_code == 0
        assert "platform" in res_list.output

        mock_get.return_value = _mock_response(
            {
                "team": {"team_id": "platform", "name": "Platform"},
                "members": [{"principal_id": "alice", "role": "lead"}],
            }
        )
        res_show = runner.invoke(
            app, ["team", "show", "platform", "--url", "http://ctrl:8000"]
        )
        assert res_show.exit_code == 0
        assert "alice" in res_show.output

        mock_post.return_value = _mock_response(
            {"team_id": "ml", "name": "ML"}, status_code=201
        )
        res_create = runner.invoke(
            app,
            ["team", "create", "ml", "--name", "ML", "--url", "http://ctrl:8000"],
        )
        assert res_create.exit_code == 0

        mock_put.return_value = _mock_response(
            {"team_id": "ml", "principal_id": "bob", "role": "lead"}
        )
        res_add = runner.invoke(
            app,
            [
                "team",
                "add-member",
                "ml",
                "bob",
                "--role",
                "lead",
                "--url",
                "http://ctrl:8000",
            ],
        )
        assert res_add.exit_code == 0

        bad_role = runner.invoke(
            app,
            [
                "team",
                "add-member",
                "ml",
                "bob",
                "--role",
                "owner",
                "--url",
                "http://ctrl:8000",
            ],
        )
        assert bad_role.exit_code != 0

        mock_delete.return_value = _mock_response({"removed": True})
        assert (
            runner.invoke(
                app,
                ["team", "remove-member", "ml", "bob", "--url", "http://ctrl:8000"],
            ).exit_code
            == 0
        )
        assert (
            runner.invoke(
                app, ["team", "delete", "ml", "--url", "http://ctrl:8000"]
            ).exit_code
            == 0
        )
