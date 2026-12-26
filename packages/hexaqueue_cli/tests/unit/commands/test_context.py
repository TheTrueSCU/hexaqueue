"""Unit tests for hq context and hq auth login/whoami/logout CLI commands."""

from pathlib import Path

import httpx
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
            "--no-verify",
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


def test_auth_login_password_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify interactive password login against /auth/login and fail-closed on 401."""
    contexts_file = tmp_path / "contexts.toml"
    monkeypatch.setenv("HEXAQUEUE_CONTEXTS_FILE", str(contexts_file))
    runner = CliRunner()

    class _MockSyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __enter__(self) -> "_MockSyncClient":
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def close(self) -> None:
            pass

        def request(self, method: str, url: str, **kwargs: object) -> httpx.Response:
            import json as _json

            raw = kwargs.get("content")
            payload = (
                _json.loads(raw.decode("utf-8"))
                if isinstance(raw, bytes)
                else (kwargs.get("json") or {})
            )
            return self.post(url, json=payload)

        def post(self, url: str, **kwargs: object) -> httpx.Response:
            payload = kwargs.get("json") or {}
            if (
                url == "https://hq.tailnet.ts.net/dashboard/auth/login"
                and isinstance(payload, dict)
                and payload.get("password") == "good-pw"
            ):
                return httpx.Response(
                    200,
                    json={
                        "user_id": "rjdw",
                        "roles": ["admin"],
                        "is_admin": True,
                        "access_token": "jwt-token-abc",
                    },
                )
            return httpx.Response(401, json={"detail": "Invalid credentials"})

    monkeypatch.setattr(httpx, "Client", _MockSyncClient)

    # Bad password fails closed and does not create contexts.toml
    res_bad = runner.invoke(
        app,
        [
            "auth",
            "login",
            "--url",
            "https://hq.tailnet.ts.net/dashboard/ui",
            "--user",
            "rjdw",
        ],
        input="wrong-pw\n",
    )
    assert res_bad.exit_code == 1
    assert not contexts_file.exists()

    # Good password authenticates and strips /dashboard/ui
    res_ok = runner.invoke(
        app,
        [
            "auth",
            "login",
            "--url",
            "https://hq.tailnet.ts.net/dashboard/ui",
            "--user",
            "rjdw",
        ],
        input="good-pw\n",
    )
    assert res_ok.exit_code == 0
    assert "as 'rjdw'" in res_ok.output

    res_whoami = runner.invoke(app, ["auth", "whoami"])
    assert res_whoami.exit_code == 0
    assert "controller: https://hq.tailnet.ts.net" in res_whoami.output
    assert "user: rjdw" in res_whoami.output
    assert "token: configured" in res_whoami.output
