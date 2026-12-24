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


def test_team_cli_context_headers_and_error_paths() -> None:
    """Cover active context headers, missing URL, description, and HTTP error exits."""
    from pydantic import SecretStr

    from hexaqueue_cli.domain.contexts import ClusterContext

    ctx = ClusterContext(
        name="prod",
        controller_url="http://prod-ctrl:8000",
        user_id="alice",
        token=SecretStr("tok-123"),
    )
    with patch("hexaqueue_cli.commands.team.resolve_active_context", return_value=None):
        no_url = runner.invoke(app, ["team", "list"])
        assert no_url.exit_code == 1
        assert "No controller URL resolved" in no_url.output

    with (
        patch("hexaqueue_cli.commands.team.resolve_active_context", return_value=ctx),
        patch("httpx.get") as mock_get,
        patch("httpx.post") as mock_post,
        patch("httpx.put") as mock_put,
        patch("httpx.delete") as mock_delete,
    ):
        mock_get.return_value = _mock_response(
            {
                "team": {
                    "team_id": "platform",
                    "name": "Platform",
                    "description": "Core infra",
                },
                "members": [],
            }
        )
        res_show = runner.invoke(app, ["team", "show", "platform", "--admin"])
        assert res_show.exit_code == 0
        assert "Core infra" in res_show.output
        sent_headers = mock_get.call_args.kwargs["headers"]
        assert sent_headers["X-Hexaqueue-User"] == "alice"
        assert sent_headers["Authorization"] == "Bearer tok-123"
        assert sent_headers["X-Hexaqueue-Elevate"] == "true"

        err_resp = _mock_response({"detail": "denied"}, status_code=403)
        mock_get.return_value = err_resp
        mock_post.return_value = err_resp
        mock_put.return_value = err_resp
        mock_delete.return_value = err_resp

        assert runner.invoke(app, ["team", "list"]).exit_code == 1
        assert runner.invoke(app, ["team", "show", "platform"]).exit_code == 1
        assert (
            runner.invoke(app, ["team", "create", "ml", "--name", "ML"]).exit_code == 1
        )
        assert runner.invoke(app, ["team", "delete", "ml"]).exit_code == 1
        assert runner.invoke(app, ["team", "add-member", "ml", "bob"]).exit_code == 1
        assert runner.invoke(app, ["team", "remove-member", "ml", "bob"]).exit_code == 1
