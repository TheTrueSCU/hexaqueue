"""Unit tests for Oracle RBAC schema DDL initialization."""

from typing import Any

from hexaqueue_dashboard.adapters.rbac_store.oracle_schema import (
    ensure_oracle_rbac_schema,
)


def test_ensure_oracle_rbac_schema_executes_ddl() -> None:
    """Verify ensure_oracle_rbac_schema runs DDL statements and commits."""
    executed: list[str] = []

    class _Cursor:
        def execute(self, sql: str) -> None:
            executed.append(sql)

        def close(self) -> None:
            return None

    class _Conn:
        committed = False

        def cursor(self) -> Any:
            return _Cursor()

        def commit(self) -> None:
            self.committed = True

    conn = _Conn()
    ensure_oracle_rbac_schema(conn)
    assert conn.committed is True
    assert len(executed) >= 8
