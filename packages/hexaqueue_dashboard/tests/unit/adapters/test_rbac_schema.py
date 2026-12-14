"""Unit tests for hexastack-db RBAC Alembic schema and migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from hexaqueue_dashboard.adapters.rbac_schema import (
    RBAC_METADATA,
    run_rbac_migrations,
)


def test_run_rbac_migrations_creates_all_tables(tmp_path: Path) -> None:
    """Verify Alembic migrations create all 8 normalized RBAC tables."""
    db_file = tmp_path / "rbac.db"
    run_rbac_migrations(f"sqlite:///{db_file}")

    conn = sqlite3.connect(db_file)
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        conn.close()

    expected = {
        "hxq_rbac_principals",
        "hxq_rbac_roles",
        "hxq_rbac_principal_roles",
        "hxq_rbac_permissions",
        "hxq_rbac_role_permissions",
        "hxq_principal_external_identities",
        "hxq_api_tokens",
        "hxq_audit_log",
        "hxq_cli_sessions",
    }
    assert expected.issubset(tables)
    assert expected.issubset(set(RBAC_METADATA.tables.keys()))
