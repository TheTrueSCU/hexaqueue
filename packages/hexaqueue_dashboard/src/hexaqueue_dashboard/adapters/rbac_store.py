"""Concrete RBAC policy store adapters (In-Memory, Local SQLite, Oracle ADB).

Notes/Architectural Intent:
    Implements `RbacPolicyPort` across three interchangeable backends:
    1. `OracleAdbRbacPolicyAdapter` for shared HA persistence in Oracle ADB.
    2. `SqliteRbacPolicyAdapter` for local single-node database persistence.
    3. `InMemoryRbacPolicyAdapter` for hermetic testing and ephemeral runs.
    Relational backends normalize principals (`hxq_rbac_principals`), roles
    (`hxq_rbac_roles`), and their many-to-many link (`hxq_rbac_principal_roles`)
    with autoincrementing integer primary keys and unique `(principal_pk, role_pk)`
    constraints.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hexaqueue_core.utils.imports import require_dependency
from hexaqueue_dashboard.domain.rbac import ExternalIdentityLink, RbacPrincipal
from hexaqueue_dashboard.ports.rbac import RbacPolicyPort

try:
    import oracledb  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional dependency
    oracledb = None


class InMemoryRbacPolicyAdapter(RbacPolicyPort):
    """Thread-local in-memory implementation of RbacPolicyPort."""

    def __init__(self, initial: list[RbacPrincipal] | None = None) -> None:
        """Initialize the in-memory store with optional seed principals."""
        self._store: dict[str, RbacPrincipal] = {}
        self._external_identities: dict[tuple[str, str], ExternalIdentityLink] = {}
        for item in initial or []:
            self._store[item.principal_id] = item

    def get_principal(self, principal_id: str) -> RbacPrincipal | None:
        """Return principal by ID or None if missing."""
        return self._store.get(principal_id)

    def upsert_principal(self, principal: RbacPrincipal) -> None:
        """Insert or replace a principal record."""
        self._store[principal.principal_id] = principal

    def list_principals(self) -> list[RbacPrincipal]:
        """Return all principals sorted by principal_id."""
        return [self._store[k] for k in sorted(self._store)]

    def delete_principal(self, principal_id: str) -> bool:
        """Remove a principal record if present."""
        removed = self._store.pop(principal_id, None) is not None
        if removed:
            for key in [
                k
                for k, v in self._external_identities.items()
                if v.principal_id == principal_id
            ]:
                del self._external_identities[key]
        return removed

    def link_external_identity(self, link: ExternalIdentityLink) -> None:
        """Link an external identity to an existing in-memory principal."""
        if link.principal_id not in self._store:
            raise KeyError(f"Principal '{link.principal_id}' does not exist.")
        provider = link.provider.strip().lower()
        key = (provider, link.external_id.strip())
        existing = self._external_identities.get(key)
        if existing is not None and existing.principal_id != link.principal_id:
            raise ValueError(
                f"External identity '{provider}:{link.external_id}' is already linked "
                f"to principal '{existing.principal_id}'."
            )
        # Enforce at most one link per (principal_id, provider)
        for old_key in [
            k
            for k, v in self._external_identities.items()
            if v.principal_id == link.principal_id and k[0] == provider
        ]:
            del self._external_identities[old_key]
        self._external_identities[key] = link.model_copy(
            update={"provider": provider, "external_id": link.external_id.strip()}
        )

    def unlink_external_identity(self, principal_id: str, provider: str) -> bool:
        """Remove an external identity link for a principal and provider."""
        norm_provider = provider.strip().lower()
        to_remove = [
            k
            for k, v in self._external_identities.items()
            if v.principal_id == principal_id and k[0] == norm_provider
        ]
        for key in to_remove:
            del self._external_identities[key]
        return bool(to_remove)

    def get_external_identities(self, principal_id: str) -> list[ExternalIdentityLink]:
        """Return external identity links for a principal sorted by provider."""
        return sorted(
            (
                v
                for v in self._external_identities.values()
                if v.principal_id == principal_id
            ),
            key=lambda item: item.provider,
        )

    def find_principal_by_external_identity(
        self, provider: str, external_id: str
    ) -> RbacPrincipal | None:
        """Resolve an RBAC principal from a linked external identity."""
        link = self._external_identities.get(
            (provider.strip().lower(), external_id.strip())
        )
        if link is None:
            return None
        return self._store.get(link.principal_id)


class SqliteRbacPolicyAdapter(RbacPolicyPort):
    """Normalized local SQLite database implementation of RbacPolicyPort."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        """Initialize local SQLite RBAC tables and foreign-key constraints.

        Args:
            db_path: Filesystem path to SQLite DB or ':memory:'.
        """
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS hxq_rbac_principals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                principal_id TEXT NOT NULL UNIQUE,
                hashed_secret TEXT NOT NULL,
                permissions_json TEXT NOT NULL,
                is_active INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS hxq_rbac_roles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role_name TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS hxq_rbac_principal_roles (
                principal_pk INTEGER NOT NULL REFERENCES hxq_rbac_principals(id) ON DELETE CASCADE,
                role_pk INTEGER NOT NULL REFERENCES hxq_rbac_roles(id) ON DELETE CASCADE,
                UNIQUE (principal_pk, role_pk)
            );
            CREATE TABLE IF NOT EXISTS hxq_principal_external_identities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                principal_pk INTEGER NOT NULL REFERENCES hxq_rbac_principals(id) ON DELETE CASCADE,
                provider TEXT NOT NULL,
                external_id TEXT NOT NULL,
                external_login TEXT NOT NULL,
                linked_at TEXT NOT NULL,
                UNIQUE (provider, external_id),
                UNIQUE (principal_pk, provider)
            );
            """
        )
        self._conn.commit()

    def _fetch_roles_for_pk(self, principal_pk: int) -> frozenset[str]:
        cur = self._conn.execute(
            """
            SELECT r.role_name
            FROM hxq_rbac_roles r
            JOIN hxq_rbac_principal_roles pr ON pr.role_pk = r.id
            WHERE pr.principal_pk = ?
            """,
            (principal_pk,),
        )
        roles = {row[0] for row in cur.fetchall()}
        return frozenset(roles) if roles else frozenset({"guest"})

    def get_principal(self, principal_id: str) -> RbacPrincipal | None:
        """Fetch an RBAC principal and its linked roles from SQLite."""
        cur = self._conn.execute(
            """
            SELECT id, principal_id, hashed_secret, permissions_json, is_active
            FROM hxq_rbac_principals
            WHERE principal_id = ?
            """,
            (principal_id,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return RbacPrincipal(
            principal_id=row[1],
            hashed_secret=row[2],
            roles=self._fetch_roles_for_pk(int(row[0])),
            permissions=frozenset(json.loads(row[3])),
            is_active=bool(row[4]),
        )

    def upsert_principal(self, principal: RbacPrincipal) -> None:
        """Insert or update an RBAC principal and its normalized role links."""
        self._conn.execute(
            """
            INSERT INTO hxq_rbac_principals
                (principal_id, hashed_secret, permissions_json, is_active)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(principal_id) DO UPDATE SET
                hashed_secret = excluded.hashed_secret,
                permissions_json = excluded.permissions_json,
                is_active = excluded.is_active
            """,
            (
                principal.principal_id,
                principal.hashed_secret,
                json.dumps(sorted(principal.permissions)),
                1 if principal.is_active else 0,
            ),
        )
        row = self._conn.execute(
            "SELECT id FROM hxq_rbac_principals WHERE principal_id = ?",
            (principal.principal_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError(
                f"Failed to resolve principal PK for '{principal.principal_id}'"
            )
        principal_pk = int(row[0])

        self._conn.execute(
            "DELETE FROM hxq_rbac_principal_roles WHERE principal_pk = ?",
            (principal_pk,),
        )
        effective_roles = principal.roles or frozenset({"guest"})
        for role_name in sorted(effective_roles):
            self._conn.execute(
                "INSERT OR IGNORE INTO hxq_rbac_roles (role_name) VALUES (?)",
                (role_name,),
            )
            role_row = self._conn.execute(
                "SELECT id FROM hxq_rbac_roles WHERE role_name = ?",
                (role_name,),
            ).fetchone()
            if role_row is None:
                raise RuntimeError(f"Failed to resolve role PK for '{role_name}'")
            self._conn.execute(
                """
                INSERT OR IGNORE INTO hxq_rbac_principal_roles (principal_pk, role_pk)
                VALUES (?, ?)
                """,
                (principal_pk, int(role_row[0])),
            )
        self._conn.commit()

    def list_principals(self) -> list[RbacPrincipal]:
        """List all RBAC principals and their linked roles from SQLite."""
        cur = self._conn.execute(
            """
            SELECT id, principal_id, hashed_secret, permissions_json, is_active
            FROM hxq_rbac_principals
            ORDER BY principal_id ASC
            """
        )
        return [
            RbacPrincipal(
                principal_id=row[1],
                hashed_secret=row[2],
                roles=self._fetch_roles_for_pk(int(row[0])),
                permissions=frozenset(json.loads(row[3])),
                is_active=bool(row[4]),
            )
            for row in cur.fetchall()
        ]

    def delete_principal(self, principal_id: str) -> bool:
        """Delete an RBAC principal (cascading link rows) from SQLite."""
        cur = self._conn.execute(
            "DELETE FROM hxq_rbac_principals WHERE principal_id = ?",
            (principal_id,),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def link_external_identity(self, link: ExternalIdentityLink) -> None:
        """Link an external identity to an existing SQLite RBAC principal."""
        provider = link.provider.strip().lower()
        external_id = link.external_id.strip()
        row = self._conn.execute(
            "SELECT id FROM hxq_rbac_principals WHERE principal_id = ?",
            (link.principal_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Principal '{link.principal_id}' does not exist.")
        principal_pk = int(row[0])

        conflict = self._conn.execute(
            """
            SELECT p.principal_id
            FROM hxq_principal_external_identities ei
            JOIN hxq_rbac_principals p ON p.id = ei.principal_pk
            WHERE ei.provider = ? AND ei.external_id = ?
            """,
            (provider, external_id),
        ).fetchone()
        if conflict is not None and str(conflict[0]) != link.principal_id:
            raise ValueError(
                f"External identity '{provider}:{external_id}' is already linked "
                f"to principal '{conflict[0]}'."
            )

        self._conn.execute(
            """
            INSERT INTO hxq_principal_external_identities
                (principal_pk, provider, external_id, external_login, linked_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(principal_pk, provider) DO UPDATE SET
                external_id = excluded.external_id,
                external_login = excluded.external_login,
                linked_at = excluded.linked_at
            """,
            (principal_pk, provider, external_id, link.external_login, link.linked_at),
        )
        self._conn.commit()

    def unlink_external_identity(self, principal_id: str, provider: str) -> bool:
        """Remove an external identity link for a principal and provider in SQLite."""
        row = self._conn.execute(
            "SELECT id FROM hxq_rbac_principals WHERE principal_id = ?",
            (principal_id,),
        ).fetchone()
        if row is None:
            return False
        cur = self._conn.execute(
            """
            DELETE FROM hxq_principal_external_identities
            WHERE principal_pk = ? AND provider = ?
            """,
            (int(row[0]), provider.strip().lower()),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def get_external_identities(self, principal_id: str) -> list[ExternalIdentityLink]:
        """Return external identity links for a principal from SQLite."""
        cur = self._conn.execute(
            """
            SELECT p.principal_id, ei.provider, ei.external_id, ei.external_login, ei.linked_at
            FROM hxq_principal_external_identities ei
            JOIN hxq_rbac_principals p ON p.id = ei.principal_pk
            WHERE p.principal_id = ?
            ORDER BY ei.provider ASC
            """,
            (principal_id,),
        )
        return [
            ExternalIdentityLink(
                principal_id=str(row[0]),
                provider=str(row[1]),
                external_id=str(row[2]),
                external_login=str(row[3]),
                linked_at=str(row[4]),
            )
            for row in cur.fetchall()
        ]

    def find_principal_by_external_identity(
        self, provider: str, external_id: str
    ) -> RbacPrincipal | None:
        """Resolve an RBAC principal from a linked external identity in SQLite."""
        row = self._conn.execute(
            """
            SELECT p.id, p.principal_id, p.hashed_secret, p.permissions_json, p.is_active
            FROM hxq_principal_external_identities ei
            JOIN hxq_rbac_principals p ON p.id = ei.principal_pk
            WHERE ei.provider = ? AND ei.external_id = ?
            """,
            (provider.strip().lower(), external_id.strip()),
        ).fetchone()
        if row is None:
            return None
        return RbacPrincipal(
            principal_id=str(row[1]),
            hashed_secret=str(row[2]),
            roles=self._fetch_roles_for_pk(int(row[0])),
            permissions=frozenset(json.loads(str(row[3]))),
            is_active=bool(row[4]),
        )


class OracleAdbRbacPolicyAdapter(RbacPolicyPort):
    """Normalized Oracle Autonomous Database implementation of RbacPolicyPort."""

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
        """Initialize Oracle ADB RBAC store adapter.

        Args:
            dsn: Oracle ADB TNS alias or EZConnect DSN.
            user: Oracle DB username.
            password: Oracle DB password.
            wallet_dir: Optional Oracle mTLS wallet directory.
            wallet_password: Optional mTLS wallet PEM/SSO password.
            connection_factory: Optional callable returning an open DB-API connection.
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
        self._schema_initialized = False

    def _connect(self) -> Any:
        if self._connection_factory is not None:
            return self._connection_factory()
        if oracledb is None:
            require_dependency(
                "oracledb",
                extra="oracle",
                package="hexaqueue-server",
                feature_name="OracleAdbRbacPolicyAdapter",
            )
            raise RuntimeError("oracledb is required for OracleAdbRbacPolicyAdapter")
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

    def _ensure_schema(self, conn: Any) -> None:
        if self._schema_initialized:
            return
        cur = conn.cursor()
        try:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS hxq_rbac_principals (
                    id NUMBER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    principal_id VARCHAR2(128) NOT NULL UNIQUE,
                    hashed_secret VARCHAR2(512) NOT NULL,
                    permissions_json CLOB NOT NULL,
                    is_active NUMBER(1) NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS hxq_rbac_roles (
                    id NUMBER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    role_name VARCHAR2(64) NOT NULL UNIQUE
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS hxq_rbac_principal_roles (
                    principal_pk NUMBER NOT NULL
                        REFERENCES hxq_rbac_principals(id) ON DELETE CASCADE,
                    role_pk NUMBER NOT NULL
                        REFERENCES hxq_rbac_roles(id) ON DELETE CASCADE,
                    CONSTRAINT uq_hxq_principal_role UNIQUE (principal_pk, role_pk)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS hxq_principal_external_identities (
                    id NUMBER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    principal_pk NUMBER NOT NULL
                        REFERENCES hxq_rbac_principals(id) ON DELETE CASCADE,
                    provider VARCHAR2(64) NOT NULL,
                    external_id VARCHAR2(128) NOT NULL,
                    external_login VARCHAR2(256) NOT NULL,
                    linked_at VARCHAR2(64) NOT NULL,
                    CONSTRAINT uq_hxq_ext_provider_id UNIQUE (provider, external_id),
                    CONSTRAINT uq_hxq_ext_principal_provider UNIQUE (principal_pk, provider)
                )
                """
            )
            conn.commit()
        finally:
            cur.close()
        self._schema_initialized = True

    def _fetch_roles_for_pk(self, cur: Any, principal_pk: int) -> frozenset[str]:
        cur.execute(
            """
            SELECT r.role_name
            FROM hxq_rbac_roles r
            JOIN hxq_rbac_principal_roles pr ON pr.role_pk = r.id
            WHERE pr.principal_pk = :1
            """,
            (principal_pk,),
        )
        roles = {str(r[0]) for r in cur.fetchall()}
        return frozenset(roles) if roles else frozenset({"guest"})

    def get_principal(self, principal_id: str) -> RbacPrincipal | None:
        """Fetch an RBAC principal and its linked roles from Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    SELECT id, principal_id, hashed_secret, permissions_json, is_active
                    FROM hxq_rbac_principals
                    WHERE principal_id = :1
                    """,
                    (principal_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                return RbacPrincipal(
                    principal_id=str(row[1]),
                    hashed_secret=str(row[2]),
                    roles=self._fetch_roles_for_pk(cur, int(row[0])),
                    permissions=frozenset(json.loads(str(row[3]))),
                    is_active=bool(row[4]),
                )
            finally:
                cur.close()
        finally:
            conn.close()

    def upsert_principal(self, principal: RbacPrincipal) -> None:
        """Insert or update an RBAC principal and its normalized role links in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    MERGE INTO hxq_rbac_principals dst
                    USING (SELECT :principal_id AS principal_id FROM DUAL) src
                    ON (dst.principal_id = src.principal_id)
                    WHEN MATCHED THEN UPDATE SET
                        hashed_secret = :hashed_secret,
                        permissions_json = :permissions_json,
                        is_active = :is_active
                    WHEN NOT MATCHED THEN INSERT
                        (principal_id, hashed_secret, permissions_json, is_active)
                        VALUES (:principal_id, :hashed_secret, :permissions_json, :is_active)
                    """,
                    {
                        "principal_id": principal.principal_id,
                        "hashed_secret": principal.hashed_secret,
                        "permissions_json": json.dumps(sorted(principal.permissions)),
                        "is_active": 1 if principal.is_active else 0,
                    },
                )
                cur.execute(
                    "SELECT id FROM hxq_rbac_principals WHERE principal_id = :1",
                    (principal.principal_id,),
                )
                pk_row = cur.fetchone()
                if pk_row is None:
                    raise RuntimeError(
                        f"Failed to resolve principal PK for '{principal.principal_id}'"
                    )
                principal_pk = int(pk_row[0])

                cur.execute(
                    "DELETE FROM hxq_rbac_principal_roles WHERE principal_pk = :1",
                    (principal_pk,),
                )
                for role_name in sorted(principal.roles or frozenset({"guest"})):
                    cur.execute(
                        """
                        MERGE INTO hxq_rbac_roles dst
                        USING (SELECT :role_name AS role_name FROM DUAL) src
                        ON (dst.role_name = src.role_name)
                        WHEN NOT MATCHED THEN INSERT (role_name) VALUES (:role_name)
                        """,
                        {"role_name": role_name},
                    )
                    cur.execute(
                        "SELECT id FROM hxq_rbac_roles WHERE role_name = :1",
                        (role_name,),
                    )
                    role_row = cur.fetchone()
                    if role_row is None:
                        raise RuntimeError(
                            f"Failed to resolve role PK for '{role_name}'"
                        )
                    cur.execute(
                        """
                        MERGE INTO hxq_rbac_principal_roles dst
                        USING (SELECT :principal_pk AS principal_pk, :role_pk AS role_pk FROM DUAL) src
                        ON (dst.principal_pk = src.principal_pk AND dst.role_pk = src.role_pk)
                        WHEN NOT MATCHED THEN INSERT (principal_pk, role_pk) VALUES (:principal_pk, :role_pk)
                        """,
                        {"principal_pk": principal_pk, "role_pk": int(role_row[0])},
                    )
                conn.commit()
            finally:
                cur.close()
        finally:
            conn.close()

    def list_principals(self) -> list[RbacPrincipal]:
        """List all RBAC principals and their linked roles from Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    SELECT id, principal_id, hashed_secret, permissions_json, is_active
                    FROM hxq_rbac_principals
                    ORDER BY principal_id ASC
                    """
                )
                rows = cur.fetchall()
                return [
                    RbacPrincipal(
                        principal_id=str(row[1]),
                        hashed_secret=str(row[2]),
                        roles=self._fetch_roles_for_pk(cur, int(row[0])),
                        permissions=frozenset(json.loads(str(row[3]))),
                        is_active=bool(row[4]),
                    )
                    for row in rows
                ]
            finally:
                cur.close()
        finally:
            conn.close()

    def delete_principal(self, principal_id: str) -> bool:
        """Delete an RBAC principal from Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    "DELETE FROM hxq_rbac_principals WHERE principal_id = :1",
                    (principal_id,),
                )
                deleted = cur.rowcount > 0
                conn.commit()
                return deleted
            finally:
                cur.close()
        finally:
            conn.close()

    def link_external_identity(self, link: ExternalIdentityLink) -> None:
        """Link an external identity to an existing Oracle ADB RBAC principal."""
        provider = link.provider.strip().lower()
        external_id = link.external_id.strip()
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT id FROM hxq_rbac_principals WHERE principal_id = :1",
                    (link.principal_id,),
                )
                pk_row = cur.fetchone()
                if pk_row is None:
                    raise KeyError(f"Principal '{link.principal_id}' does not exist.")
                principal_pk = int(pk_row[0])

                cur.execute(
                    """
                    SELECT p.principal_id
                    FROM hxq_principal_external_identities ei
                    JOIN hxq_rbac_principals p ON p.id = ei.principal_pk
                    WHERE ei.provider = :1 AND ei.external_id = :2
                    """,
                    (provider, external_id),
                )
                conflict = cur.fetchone()
                if conflict is not None and str(conflict[0]) != link.principal_id:
                    raise ValueError(
                        f"External identity '{provider}:{external_id}' is already linked "
                        f"to principal '{conflict[0]}'."
                    )

                cur.execute(
                    """
                    MERGE INTO hxq_principal_external_identities dst
                    USING (
                        SELECT :principal_pk AS principal_pk, :provider AS provider FROM DUAL
                    ) src
                    ON (dst.principal_pk = src.principal_pk AND dst.provider = src.provider)
                    WHEN MATCHED THEN UPDATE SET
                        external_id = :external_id,
                        external_login = :external_login,
                        linked_at = :linked_at
                    WHEN NOT MATCHED THEN INSERT
                        (principal_pk, provider, external_id, external_login, linked_at)
                        VALUES (:principal_pk, :provider, :external_id, :external_login, :linked_at)
                    """,
                    {
                        "principal_pk": principal_pk,
                        "provider": provider,
                        "external_id": external_id,
                        "external_login": link.external_login,
                        "linked_at": link.linked_at,
                    },
                )
                conn.commit()
            finally:
                cur.close()
        finally:
            conn.close()

    def unlink_external_identity(self, principal_id: str, provider: str) -> bool:
        """Remove an external identity link for a principal and provider in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT id FROM hxq_rbac_principals WHERE principal_id = :1",
                    (principal_id,),
                )
                pk_row = cur.fetchone()
                if pk_row is None:
                    return False
                cur.execute(
                    """
                    DELETE FROM hxq_principal_external_identities
                    WHERE principal_pk = :1 AND provider = :2
                    """,
                    (int(pk_row[0]), provider.strip().lower()),
                )
                deleted = cur.rowcount > 0
                conn.commit()
                return deleted
            finally:
                cur.close()
        finally:
            conn.close()

    def get_external_identities(self, principal_id: str) -> list[ExternalIdentityLink]:
        """Return external identity links for a principal from Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    SELECT p.principal_id, ei.provider, ei.external_id, ei.external_login, ei.linked_at
                    FROM hxq_principal_external_identities ei
                    JOIN hxq_rbac_principals p ON p.id = ei.principal_pk
                    WHERE p.principal_id = :1
                    ORDER BY ei.provider ASC
                    """,
                    (principal_id,),
                )
                return [
                    ExternalIdentityLink(
                        principal_id=str(row[0]),
                        provider=str(row[1]),
                        external_id=str(row[2]),
                        external_login=str(row[3]),
                        linked_at=str(row[4]),
                    )
                    for row in cur.fetchall()
                ]
            finally:
                cur.close()
        finally:
            conn.close()

    def find_principal_by_external_identity(
        self, provider: str, external_id: str
    ) -> RbacPrincipal | None:
        """Resolve an RBAC principal from a linked external identity in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    SELECT p.id, p.principal_id, p.hashed_secret, p.permissions_json, p.is_active
                    FROM hxq_principal_external_identities ei
                    JOIN hxq_rbac_principals p ON p.id = ei.principal_pk
                    WHERE ei.provider = :1 AND ei.external_id = :2
                    """,
                    (provider.strip().lower(), external_id.strip()),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                return RbacPrincipal(
                    principal_id=str(row[1]),
                    hashed_secret=str(row[2]),
                    roles=self._fetch_roles_for_pk(cur, int(row[0])),
                    permissions=frozenset(json.loads(str(row[3]))),
                    is_active=bool(row[4]),
                )
            finally:
                cur.close()
        finally:
            conn.close()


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
