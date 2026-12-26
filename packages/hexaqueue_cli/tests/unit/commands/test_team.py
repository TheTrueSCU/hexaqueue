"""Unit tests for hq team CLI subcommands (#383)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from hexaqueue_cli.commands.team import _build_client
from hexaqueue_cli.main import app
from hexaqueue_client import ClientResponseError

runner = CliRunner()


def _fake_client() -> MagicMock:
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = None
    return client


def test_team_cli_crud_commands() -> None:
    """Verify hq team list/show/create/add-member/remove-member/delete commands."""
    client = _fake_client()
    client.list_teams.return_value = [
        {"team_id": "platform", "name": "Platform", "description": "Core"}
    ]
    client.get_team.return_value = {
        "team": {"team_id": "platform", "name": "Platform"},
        "members": [{"principal_id": "alice", "role": "lead"}],
    }
    client.create_team.return_value = {"team_id": "ml", "name": "ML"}
    client.set_team_member.return_value = {
        "team_id": "ml",
        "principal_id": "bob",
        "role": "lead",
    }
    client.remove_team_member.return_value = {"removed": True}
    client.delete_team.return_value = {"deleted": True}

    with patch("hexaqueue_cli.commands.team._build_client", return_value=client):
        res_list = runner.invoke(app, ["team", "list", "--url", "http://ctrl:8000"])
        assert res_list.exit_code == 0
        assert "platform" in res_list.output

        res_show = runner.invoke(
            app, ["team", "show", "platform", "--url", "http://ctrl:8000"]
        )
        assert res_show.exit_code == 0
        assert "alice" in res_show.output

        res_create = runner.invoke(
            app,
            ["team", "create", "ml", "--name", "ML", "--url", "http://ctrl:8000"],
        )
        assert res_create.exit_code == 0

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

    with patch("hexaqueue_cli.commands.team.resolve_active_context", return_value=ctx):
        built = _build_client(None, None, admin=True)
        assert built._config.user_id == "alice"
        assert built._config.api_token == "tok-123"
        assert built._config.elevate is True
        built.close()

    client = _fake_client()
    client.get_team.return_value = {
        "team": {
            "team_id": "platform",
            "name": "Platform",
            "description": "Core infra",
        },
        "members": [],
    }
    with (
        patch("hexaqueue_cli.commands.team.resolve_active_context", return_value=ctx),
        patch("hexaqueue_cli.commands.team._build_client", return_value=client),
    ):
        res_show = runner.invoke(app, ["team", "show", "platform", "--admin"])
        assert res_show.exit_code == 0
        assert "Core infra" in res_show.output

        err = ClientResponseError(403, "denied")
        client.list_teams.side_effect = err
        client.get_team.side_effect = err
        client.create_team.side_effect = err
        client.delete_team.side_effect = err
        client.set_team_member.side_effect = err
        client.remove_team_member.side_effect = err

        assert runner.invoke(app, ["team", "list"]).exit_code == 1
        assert runner.invoke(app, ["team", "show", "platform"]).exit_code == 1
        assert (
            runner.invoke(app, ["team", "create", "ml", "--name", "ML"]).exit_code == 1
        )
        assert runner.invoke(app, ["team", "delete", "ml"]).exit_code == 1
        assert runner.invoke(app, ["team", "add-member", "ml", "bob"]).exit_code == 1
        assert runner.invoke(app, ["team", "remove-member", "ml", "bob"]).exit_code == 1
