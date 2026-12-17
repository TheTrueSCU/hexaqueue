"""Concrete RBAC policy store adapters (In-Memory, Local SQLite, Oracle ADB).

Notes/Architectural Intent:
    Implements ``RbacPolicyPort`` across three interchangeable backends:
    1. ``OracleAdbRbacPolicyAdapter`` for shared HA persistence in Oracle ADB.
    2. ``SqliteRbacPolicyAdapter`` for local single-node database persistence.
    3. ``InMemoryRbacPolicyAdapter`` for hermetic testing and ephemeral runs.
"""

from __future__ import annotations

import os
from pathlib import Path

from hexaqueue_dashboard.adapters.rbac_store.memory import InMemoryRbacPolicyAdapter
from hexaqueue_dashboard.adapters.rbac_store.oracle import OracleAdbRbacPolicyAdapter
from hexaqueue_dashboard.adapters.rbac_store.sqlite import SqliteRbacPolicyAdapter
from hexaqueue_dashboard.ports.rbac import RbacPolicyPort


def create_rbac_policy_store(
    *,
    oracle_dsn: str | None = None,
    sqlite_path: str | Path | None = None,
) -> RbacPolicyPort:
    """Instantiate the configured RbacPolicyPort adapter (Oracle ADB -> SQLite -> Memory).

    Args:
        oracle_dsn: Optional Oracle ADB DSN override.
        sqlite_path: Optional local SQLite DB path override.

    Returns:
        Configured RbacPolicyPort adapter instance.
    """
    effective_dsn = oracle_dsn or os.environ.get("HEXAQUEUE_ORACLE_ADB_DSN")
    if effective_dsn:
        return OracleAdbRbacPolicyAdapter(dsn=effective_dsn)
    effective_sqlite = sqlite_path or os.environ.get("HEXAQUEUE_RBAC_DB_PATH")
    if effective_sqlite:
        return SqliteRbacPolicyAdapter(db_path=effective_sqlite)
    return InMemoryRbacPolicyAdapter()


__all__ = [
    "create_rbac_policy_store",
    "InMemoryRbacPolicyAdapter",
    "OracleAdbRbacPolicyAdapter",
    "SqliteRbacPolicyAdapter",
]
