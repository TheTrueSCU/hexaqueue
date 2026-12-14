"""Unit tests for hq context and hq auth login/whoami/logout CLI commands."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from hexaqueue_cli.main import app


def test_context_and_auth_cli_lifecycle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify hq context add/list/use/current/remove and hq auth login/whoami/logout."""
    contexts_file = tmp_path / "contexts.toml"
    monkeypatch.setenv("HEXAQUEUE_CONTEXTS_FILE", str(contexts_file))
    runner = CliRunner()

    res_add = runner.invoke(
        app,
        [
            "context",
            "add",
            "oci-prod",
            "--url",
            "https://hq.tailnet.ts.net",
            "--user",
            "rjdw",
        ],
    )
    assert res_add.exit_code == 0

    res_list = runner.invoke(app, ["context", "list"])
    assert res_list.exit_code == 0
    assert "oci-prod" in res_list.output

    res_login = runner.invoke(
        app,
        [
            "auth",
            "login",
            "--cluster",
            "oci-prod",
            "--user",
            "rjdw",
            "--token",
            "secret-bearer-xyz",
        ],
    )
    assert res_login.exit_code == 0

    res_whoami = runner.invoke(app, ["auth", "whoami"])
    assert res_whoami.exit_code == 0
    assert "user: rjdw" in res_whoami.output
    assert "token: configured" in res_whoami.output
    assert "secret-bearer-xyz" not in res_whoami.output

    res_use_local = runner.invoke(app, ["context", "use", "local"])
    assert res_use_local.exit_code == 0
    res_cur = runner.invoke(app, ["context", "current"])
    assert res_cur.exit_code == 0
    assert "local" in res_cur.output

    res_use_prod = runner.invoke(app, ["context", "use", "oci-prod"])
    assert res_use_prod.exit_code == 0

    res_logout = runner.invoke(app, ["auth", "logout"])
    assert res_logout.exit_code == 0
    res_whoami_after = runner.invoke(app, ["auth", "whoami"])
    assert "token: none" in res_whoami_after.output

    res_rm = runner.invoke(app, ["context", "remove", "oci-prod"])
    assert res_rm.exit_code == 0
