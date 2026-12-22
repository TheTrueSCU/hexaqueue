"""Oracle Autonomous Database RBAC policy store adapter.

Notes/Architectural Intent:
    Implements ``RbacPolicyPort`` for shared HA persistence in Oracle ADB.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from hexaqueue_core.utils.imports import require_dependency
from hexaqueue_dashboard.adapters.rbac_store.oracle_schema import (
    ensure_oracle_rbac_schema,
)
from hexaqueue_dashboard.adapters.rbac_store.oracle_teams import _OracleTeamsMixin
from hexaqueue_dashboard.adapters.rbac_store.oracle_tokens import (
    _OracleTokensSessionsMixin,
)
from hexaqueue_dashboard.domain.rbac import ExternalIdentityLink, RbacPrincipal
from hexaqueue_dashboard.ports.rbac import RbacPolicyPort

try:
    import oracledb  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional dependency
    oracledb = None


class OracleAdbRbacPolicyAdapter(
    _OracleTeamsMixin, _OracleTokensSessionsMixin, RbacPolicyPort
):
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
        ensure_oracle_rbac_schema(conn)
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


__all__ = ["OracleAdbRbacPolicyAdapter"]
