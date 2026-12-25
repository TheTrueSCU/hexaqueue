"""Unit tests for hexaqueue_cli password rotation adapter (online + offline fallback)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from hexastack_auth.adapters.password import Pbkdf2PasswordHasher
from pydantic import SecretStr

from hexaqueue_cli.adapters.auth_rotation import (
    rotate_dashboard_password,
    rotate_password_offline,
    rotate_password_online,
)


def _init_sqlite_rbac(db_path: Path, username: str, password: str) -> None:
    hasher = Pbkdf2PasswordHasher()
    hashed = hasher.hash_password(password)
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS hxq_rbac_principals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                principal_id TEXT UNIQUE NOT NULL,
                hashed_secret TEXT NOT NULL,
                permissions_json TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        conn.execute(
            """
            INSERT INTO hxq_rbac_principals (principal_id, hashed_secret, permissions_json, is_active)
            VALUES (?, ?, '[]', 1)
            """,
            (username, hashed),
        )
        conn.commit()


def test_rotate_password_online_success_and_error() -> None:
    """Verify online rotation posts SecretStr payload and surfaces HTTP errors."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        if body["current_secret"] == "wrong":
            return httpx.Response(
                401, json={"detail": "Invalid username or credential."}
            )
        return httpx.Response(
            200,
            json={"status": "rotated", "principal_id": body["username"]},
        )

    transport = httpx.MockTransport(handler)
    msg = rotate_password_online(
        "http://127.0.0.1:8080",
        "rjdw",
        SecretStr("old-secret"),
        SecretStr("new-secret"),
        transport=transport,
    )
    assert "rjdw" in msg

    with pytest.raises(ValueError, match="HTTP 401"):
        rotate_password_online(
            "http://127.0.0.1:8080",
            "rjdw",
            SecretStr("wrong"),
            SecretStr("new-secret"),
            transport=transport,
        )


def test_rotate_password_offline_sqlite_and_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify offline SQLite rotation and automatic fallback when dashboard is unreachable."""
    monkeypatch.delenv("HEXAQUEUE_ORACLE_ADB_DSN", raising=False)
    db_path = tmp_path / "rbac.db"
    _init_sqlite_rbac(db_path, "rjdw", "initial-pw")
    monkeypatch.setenv("HEXAQUEUE_RBAC_DB_PATH", str(db_path))

    def unreachable_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    msg = rotate_dashboard_password(
        "rjdw",
        SecretStr("initial-pw"),
        SecretStr("rotated-pw"),
        dashboard_url="http://127.0.0.1:8080",
        transport=httpx.MockTransport(unreachable_handler),
    )
    assert "offline in SQLite" in msg

    hasher = Pbkdf2PasswordHasher()
    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute(
            "SELECT hashed_secret FROM hxq_rbac_principals WHERE principal_id = 'rjdw'"
        ).fetchone()
    assert row is not None
    verified_new = hasher.verify_password("rotated-pw", str(row[0]))
    assert verified_new is True

    with pytest.raises(ValueError, match="Current password verification failed"):
        rotate_password_offline(
            "rjdw",
            SecretStr("wrong-pw"),
            SecretStr("another-pw"),
        )


def test_rotate_password_offline_requires_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify missing ADB/SQLite configuration raises RuntimeError."""
    monkeypatch.delenv("HEXAQUEUE_ORACLE_ADB_DSN", raising=False)
    monkeypatch.delenv("HEXAQUEUE_RBAC_DB_PATH", raising=False)
    with pytest.raises(RuntimeError, match="No offline RBAC store configured"):
        rotate_password_offline(
            "rjdw",
            SecretStr("old"),
            SecretStr("new"),
        )


def test_rotate_password_online_non_json_error() -> None:
    """Non-JSON error bodies fall back to raw response text."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Internal Server Failure")

    with pytest.raises(ValueError, match="Internal Server Failure"):
        rotate_password_online(
            "http://127.0.0.1:8080",
            "rjdw",
            SecretStr("old"),
            SecretStr("new"),
            transport=httpx.MockTransport(handler),
        )


def test_rotate_password_offline_sqlite_missing_principal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline SQLite rotation rejects missing principals."""
    monkeypatch.delenv("HEXAQUEUE_ORACLE_ADB_DSN", raising=False)
    db_path = tmp_path / "rbac.db"
    _init_sqlite_rbac(db_path, "alice", "secret")
    with pytest.raises(ValueError, match="not found or inactive"):
        rotate_password_offline(
            "ghost",
            SecretStr("secret"),
            SecretStr("new-secret"),
            sqlite_path=str(db_path),
        )


def test_rotate_password_offline_oracle_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover Oracle ADB connect, missing driver, success, bad secret, and missing user."""
    from hexaqueue_cli.adapters import auth_rotation

    monkeypatch.setenv("HEXAQUEUE_ORACLE_ADB_DSN", "mock_dsn")
    monkeypatch.setenv("HEXAQUEUE_ORACLE_ADB_USER", "ADMIN")
    monkeypatch.setenv("HEXAQUEUE_ORACLE_ADB_PASSWORD", "pw")
    monkeypatch.setenv("HEXAQUEUE_ORACLE_ADB_WALLET_DIR", "/tmp/wallet")
    monkeypatch.setenv("HEXAQUEUE_ORACLE_ADB_WALLET_PASSWORD", "wpw")

    # Missing driver branch
    monkeypatch.setattr(auth_rotation, "oracledb", None)
    with pytest.raises(RuntimeError, match="oracledb is not installed"):
        rotate_dashboard_password(
            "rjdw", SecretStr("old"), SecretStr("new"), offline=True
        )

    hasher = Pbkdf2PasswordHasher()
    stored_hash = hasher.hash_password("current-pw")
    state: dict[str, object] = {"row": (stored_hash, 1), "updated": None}

    class _FakeCursor:
        def execute(self, sql: str, params: tuple[object, ...]) -> None:
            if "UPDATE" in sql:
                state["updated"] = params

        def fetchone(self) -> object:
            return state["row"]

        def close(self) -> None:
            return None

    class _FakeConn:
        def cursor(self) -> _FakeCursor:
            return _FakeCursor()

        def commit(self) -> None:
            return None

        def close(self) -> None:
            return None

    class _FakeOracle:
        @staticmethod
        def connect(**kwargs: object) -> _FakeConn:
            assert kwargs["dsn"] == "mock_dsn"
            assert kwargs["wallet_location"] == "/tmp/wallet"
            return _FakeConn()

    monkeypatch.setattr(auth_rotation, "oracledb", _FakeOracle)

    msg = rotate_password_offline("rjdw", SecretStr("current-pw"), SecretStr("next-pw"))
    assert "Oracle ADB" in msg
    assert state["updated"] is not None

    with pytest.raises(ValueError, match="Current password verification failed"):
        rotate_password_offline("rjdw", SecretStr("wrong-pw"), SecretStr("next-pw"))

    state["row"] = None
    with pytest.raises(ValueError, match="not found or inactive"):
        rotate_password_offline("ghost", SecretStr("current-pw"), SecretStr("next-pw"))
