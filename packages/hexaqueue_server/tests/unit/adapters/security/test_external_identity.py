"""Unit tests for external identity resolver adapters."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from hexaqueue_server.adapters.security.external_identity import (
    InMemoryExternalIdentityResolverAdapter,
    OracleAdbExternalIdentityResolverAdapter,
    SqliteExternalIdentityResolverAdapter,
    create_external_identity_resolver,
)


def _seed_sqlite_rbac(db_path: Path, *, is_active: int = 1) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE hxq_rbac_principals (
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
            CREATE TABLE hxq_principal_external_identities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                principal_pk INTEGER NOT NULL,
                provider TEXT NOT NULL,
                external_id TEXT NOT NULL,
                external_login TEXT NOT NULL,
                linked_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO hxq_rbac_principals (id, principal_id, hashed_secret, permissions_json, is_active) VALUES (1, 'rjdw', 'hash', '[]', ?)",
            (is_active,),
        )
        conn.execute(
            "INSERT INTO hxq_principal_external_identities (principal_pk, provider, external_id, external_login, linked_at) VALUES (1, 'github', '57961660', 'TheTrueSCU', '2026-12-13T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()


def test_in_memory_external_identity_resolver() -> None:
    """Verify InMemoryExternalIdentityResolverAdapter lookup and empty-input fail-closed."""
    adapter = InMemoryExternalIdentityResolverAdapter({("GitHub", "57961660"): "rjdw"})
    adapter.bind("gitlab", "101", "alice")

    gh_user = adapter.find_principal_by_external_identity("github", "57961660")
    gl_user = adapter.find_principal_by_external_identity("GitLab", "101")
    missing = adapter.find_principal_by_external_identity("github", "999")
    blank = adapter.find_principal_by_external_identity("github", " ")

    assert gh_user == "rjdw"
    assert gl_user == "alice"
    assert missing is None
    assert blank is None


def test_sqlite_external_identity_resolver(tmp_path: Path) -> None:
    """Verify SqliteExternalIdentityResolverAdapter resolves active principals only."""
    missing_db = tmp_path / "missing.db"
    missing_adapter = SqliteExternalIdentityResolverAdapter(missing_db)
    assert (
        missing_adapter.find_principal_by_external_identity("github", "57961660")
        is None
    )

    active_db = tmp_path / "active.db"
    _seed_sqlite_rbac(active_db, is_active=1)
    active_adapter = SqliteExternalIdentityResolverAdapter(active_db)
    resolved = active_adapter.find_principal_by_external_identity("github", "57961660")
    unlinked = active_adapter.find_principal_by_external_identity("github", "0000")
    assert resolved == "rjdw"
    assert unlinked is None

    inactive_db = tmp_path / "inactive.db"
    _seed_sqlite_rbac(inactive_db, is_active=0)
    inactive_adapter = SqliteExternalIdentityResolverAdapter(inactive_db)
    inactive_res = inactive_adapter.find_principal_by_external_identity(
        "github", "57961660"
    )
    assert inactive_res is None


def test_oracle_adb_external_identity_resolver_mocked() -> None:
    """Verify OracleAdbExternalIdentityResolverAdapter query and active check."""

    class _FakeCursor:
        def __init__(self, row: tuple[Any, ...] | None) -> None:
            self._row = row
            self.closed = False

        def execute(self, _sql: str, _params: tuple[str, str]) -> None:
            return None

        def fetchone(self) -> tuple[Any, ...] | None:
            return self._row

        def close(self) -> None:
            self.closed = True

    class _FakeConn:
        def __init__(self, row: tuple[Any, ...] | None) -> None:
            self._row = row
            self.closed = False

        def cursor(self) -> _FakeCursor:
            return _FakeCursor(self._row)

        def close(self) -> None:
            self.closed = True

    active = OracleAdbExternalIdentityResolverAdapter(
        dsn="fake", connection_factory=lambda: _FakeConn(("rjdw", 1))
    )
    inactive = OracleAdbExternalIdentityResolverAdapter(
        dsn="fake", connection_factory=lambda: _FakeConn(("rjdw", 0))
    )
    missing = OracleAdbExternalIdentityResolverAdapter(
        dsn="fake", connection_factory=lambda: _FakeConn(None)
    )

    assert active.find_principal_by_external_identity("github", "57961660") == "rjdw"
    assert inactive.find_principal_by_external_identity("github", "57961660") is None
    assert missing.find_principal_by_external_identity("github", "57961660") is None


def test_create_external_identity_resolver_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify factory precedence: Oracle ADB -> SQLite -> InMemory."""
    monkeypatch.delenv("HEXAQUEUE_ORACLE_ADB_DSN", raising=False)
    monkeypatch.delenv("HEXAQUEUE_RBAC_DB_PATH", raising=False)
    mem = create_external_identity_resolver()
    assert isinstance(mem, InMemoryExternalIdentityResolverAdapter)

    db_file = tmp_path / "rbac.db"
    monkeypatch.setenv("HEXAQUEUE_RBAC_DB_PATH", str(db_file))
    sqlite_res = create_external_identity_resolver()
    assert isinstance(sqlite_res, SqliteExternalIdentityResolverAdapter)

    monkeypatch.setenv("HEXAQUEUE_ORACLE_ADB_DSN", "hxq_tp")
    oracle_res = create_external_identity_resolver()
    assert isinstance(oracle_res, OracleAdbExternalIdentityResolverAdapter)
