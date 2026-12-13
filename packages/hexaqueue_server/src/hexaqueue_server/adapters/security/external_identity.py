"""External identity resolver adapters backed by InMemory, SQLite, or Oracle ADB.

Notes/Architectural Intent:
    Queries the shared ``hxq_principal_external_identities`` and
    ``hxq_rbac_principals`` tables provisioned by ``hexaqueue-dashboard`` so
    ``hexaqueue-server`` can resolve verified OIDC actor IDs without introducing
    a circular dependency on ``hexaqueue-dashboard``.
"""

import os
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hexaqueue_server.ports.identity import ExternalIdentityResolverPort


class InMemoryExternalIdentityResolverAdapter(ExternalIdentityResolverPort):
    """In-memory external identity resolver for hermetic unit and integration tests."""

    def __init__(
        self,
        mappings: dict[tuple[str, str], str] | None = None,
    ) -> None:
        """Initialize in-memory external identity mappings.

        Args:
            mappings: Optional mapping of ``(provider, external_id)`` to ``principal_id``.
        """
        self._mappings: dict[tuple[str, str], str] = {
            (prov.strip().lower(), ext_id.strip()): principal_id
            for (prov, ext_id), principal_id in (mappings or {}).items()
        }

    def bind(self, provider: str, external_id: str, principal_id: str) -> None:
        """Register or update an external identity mapping.

        Args:
            provider: External identity provider name (e.g. ``'github'``).
            external_id: Immutable provider user identifier.
            principal_id: Local principal identifier.
        """
        self._mappings[(provider.strip().lower(), external_id.strip())] = principal_id

    def find_principal_by_external_identity(
        self, provider: str, external_id: str
    ) -> str | None:
        """Resolve a local principal ID from the in-memory mapping.

        Args:
            provider: External identity provider name.
            external_id: Immutable provider user identifier.

        Returns:
            Mapped ``principal_id`` if found, otherwise ``None``.
        """
        norm_provider = provider.strip().lower()
        norm_external_id = external_id.strip()
        if not norm_provider or not norm_external_id:
            return None
        return self._mappings.get((norm_provider, norm_external_id))


class SqliteExternalIdentityResolverAdapter(ExternalIdentityResolverPort):
    """Read-only SQLite external identity resolver against ``HEXAQUEUE_RBAC_DB_PATH``."""

    def __init__(self, db_path: str | Path) -> None:
        """Initialize SQLite external identity resolver.

        Args:
            db_path: Path to the SQLite RBAC database file.
        """
        self._db_path = str(db_path)

    def find_principal_by_external_identity(
        self, provider: str, external_id: str
    ) -> str | None:
        """Resolve an active local principal ID from SQLite.

        Args:
            provider: External identity provider name.
            external_id: Immutable provider user identifier.

        Returns:
            Active ``principal_id`` if linked and active, otherwise ``None``.
        """
        norm_provider = provider.strip().lower()
        norm_external_id = external_id.strip()
        if not norm_provider or not norm_external_id:
            return None
        if self._db_path != ":memory:" and not Path(self._db_path).exists():
            return None

        conn = sqlite3.connect(self._db_path)
        try:
            row = conn.execute(
                """
                SELECT p.principal_id, p.is_active
                FROM hxq_principal_external_identities ei
                JOIN hxq_rbac_principals p ON p.id = ei.principal_pk
                WHERE ei.provider = ? AND ei.external_id = ?
                """,
                (norm_provider, norm_external_id),
            ).fetchone()
            if row is None or not bool(row[1]):
                return None
            return str(row[0])
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()


class OracleAdbExternalIdentityResolverAdapter(ExternalIdentityResolverPort):
    """Read-only Oracle ADB external identity resolver."""

    def __init__(
        self,
        *,
        dsn: str | None = None,
        user: str | None = None,
        password: str | None = None,
        wallet_dir: str | None = None,
        wallet_password: str | None = None,
        connection_factory: Callable[[], Any] | None = None,
    ) -> None:
        """Initialize Oracle ADB external identity resolver.

        Args:
            dsn: Oracle ADB TNS alias or EZConnect DSN.
            user: Oracle database username.
            password: Oracle database password.
            wallet_dir: Optional Oracle mTLS wallet directory.
            wallet_password: Optional Oracle mTLS wallet password.
            connection_factory: Optional callable returning a DB-API connection for testing.
        """
        self._dsn = dsn or os.environ.get("HEXAQUEUE_ORACLE_ADB_DSN", "")
        self._user = user or os.environ.get("HEXAQUEUE_ORACLE_ADB_USER", "ADMIN")
        self._password = password or os.environ.get("HEXAQUEUE_ORACLE_ADB_PASSWORD", "")
        self._wallet_dir = wallet_dir or os.environ.get(
            "HEXAQUEUE_ORACLE_ADB_WALLET_DIR"
        )
        self._wallet_password = wallet_password or os.environ.get(
            "HEXAQUEUE_ORACLE_ADB_WALLET_PASSWORD"
        )
        self._connection_factory = connection_factory

    def _connect(self) -> Any:
        if self._connection_factory is not None:
            return self._connection_factory()
        import oracledb

        kwargs: dict[str, Any] = {
            "user": self._user,
            "password": self._password,
            "dsn": self._dsn,
        }
        if self._wallet_dir:
            kwargs["config_dir"] = self._wallet_dir
            kwargs["wallet_location"] = self._wallet_dir
        if self._wallet_password:
            kwargs["wallet_password"] = self._wallet_password
        return oracledb.connect(**kwargs)

    def find_principal_by_external_identity(
        self, provider: str, external_id: str
    ) -> str | None:
        """Resolve an active local principal ID from Oracle ADB.

        Args:
            provider: External identity provider name.
            external_id: Immutable provider user identifier.

        Returns:
            Active ``principal_id`` if linked and active, otherwise ``None``.
        """
        norm_provider = provider.strip().lower()
        norm_external_id = external_id.strip()
        if not norm_provider or not norm_external_id:
            return None

        conn = self._connect()
        try:
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    SELECT p.principal_id, p.is_active
                    FROM hxq_principal_external_identities ei
                    JOIN hxq_rbac_principals p ON p.id = ei.principal_pk
                    WHERE ei.provider = :1 AND ei.external_id = :2
                    """,
                    (norm_provider, norm_external_id),
                )
                row = cur.fetchone()
                if row is None or not bool(row[1]):
                    return None
                return str(row[0])
            finally:
                cur.close()
        finally:
            conn.close()


def create_external_identity_resolver(
    *,
    oracle_dsn: str | None = None,
    sqlite_path: str | None = None,
) -> ExternalIdentityResolverPort:
    """Instantiate the configured ExternalIdentityResolverPort adapter.

    Args:
        oracle_dsn: Optional Oracle ADB DSN override.
        sqlite_path: Optional SQLite DB path override.

    Returns:
        Configured ExternalIdentityResolverPort instance (Oracle ADB -> SQLite -> InMemory).
    """
    effective_dsn = oracle_dsn or os.environ.get("HEXAQUEUE_ORACLE_ADB_DSN")
    if effective_dsn:
        return OracleAdbExternalIdentityResolverAdapter(dsn=effective_dsn)
    effective_sqlite = sqlite_path or os.environ.get("HEXAQUEUE_RBAC_DB_PATH")
    if effective_sqlite:
        return SqliteExternalIdentityResolverAdapter(db_path=effective_sqlite)
    return InMemoryExternalIdentityResolverAdapter()


__all__ = [
    "create_external_identity_resolver",
    "InMemoryExternalIdentityResolverAdapter",
    "OracleAdbExternalIdentityResolverAdapter",
    "SqliteExternalIdentityResolverAdapter",
]
