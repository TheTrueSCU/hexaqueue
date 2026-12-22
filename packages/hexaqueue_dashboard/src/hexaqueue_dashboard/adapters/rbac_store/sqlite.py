"""Local SQLite RBAC policy store adapter.

Notes/Architectural Intent:
    Implements ``RbacPolicyPort`` for local single-node database persistence.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from hexaqueue_core.domain.rbac import ApiTokenSpec, AuditLogEntry, CliSessionRecord
from hexaqueue_dashboard.adapters.rbac_schema import run_rbac_migrations
from hexaqueue_dashboard.adapters.rbac_store.sqlite_teams import _SqliteTeamsMixin
from hexaqueue_dashboard.domain.rbac import ExternalIdentityLink, RbacPrincipal
from hexaqueue_dashboard.ports.rbac import RbacPolicyPort


class SqliteRbacPolicyAdapter(_SqliteTeamsMixin, RbacPolicyPort):
    """Normalized local SQLite database implementation of RbacPolicyPort."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        """Initialize local SQLite RBAC tables and foreign-key constraints.

        Args:
            db_path: Filesystem path to SQLite DB or ':memory:'.
        """
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            resolved = Path(self._db_path).resolve()
            resolved.parent.mkdir(parents=True, exist_ok=True)
            run_rbac_migrations(f"sqlite:///{resolved}")
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self._db_path == ":memory:":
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
                CREATE TABLE IF NOT EXISTS hxq_rbac_permissions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    permission_name TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS hxq_rbac_role_permissions (
                    role_pk INTEGER NOT NULL REFERENCES hxq_rbac_roles(id) ON DELETE CASCADE,
                    permission_pk INTEGER NOT NULL REFERENCES hxq_rbac_permissions(id) ON DELETE CASCADE,
                    UNIQUE (role_pk, permission_pk)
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
                CREATE TABLE IF NOT EXISTS hxq_api_tokens (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token_id TEXT NOT NULL UNIQUE,
                    principal_pk INTEGER NOT NULL REFERENCES hxq_rbac_principals(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    token_prefix TEXT NOT NULL UNIQUE,
                    hashed_secret TEXT NOT NULL,
                    permissions_json TEXT NOT NULL,
                    allowed_queues_json TEXT NOT NULL,
                    allowed_templates_json TEXT NOT NULL,
                    max_concurrency INTEGER,
                    expires_at TEXT,
                    created_at TEXT NOT NULL,
                    revoked_at TEXT,
                    is_active INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hxq_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    timestamp TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    resource_type TEXT NOT NULL,
                    resource_id TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hxq_cli_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL UNIQUE,
                    principal_pk INTEGER NOT NULL REFERENCES hxq_rbac_principals(id) ON DELETE CASCADE,
                    device_label TEXT NOT NULL,
                    os_name TEXT NOT NULL DEFAULT 'unknown',
                    client_ip TEXT NOT NULL DEFAULT 'unknown',
                    jti TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'active',
                    issued_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    revoked_at TEXT,
                    is_active INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hxq_teams (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    team_id TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hxq_team_memberships (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    team_pk INTEGER NOT NULL REFERENCES hxq_teams(id) ON DELETE CASCADE,
                    principal_pk INTEGER NOT NULL REFERENCES hxq_rbac_principals(id) ON DELETE CASCADE,
                    role TEXT NOT NULL DEFAULT 'member',
                    created_at TEXT NOT NULL,
                    UNIQUE (team_pk, principal_pk)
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

    def create_api_token(self, token: ApiTokenSpec) -> None:
        """Persist a scoped API token in SQLite."""
        row = self._conn.execute(
            "SELECT id FROM hxq_rbac_principals WHERE principal_id = ?",
            (token.principal_id,),
        ).fetchone()
        if row is None:
            msg = f"Unknown principal_id: {token.principal_id}"
            raise KeyError(msg)
        self._conn.execute(
            """
            INSERT INTO hxq_api_tokens (
                token_id, principal_pk, name, token_prefix, hashed_secret,
                permissions_json, allowed_queues_json, allowed_templates_json,
                max_concurrency, expires_at, created_at, revoked_at, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                token.token_id,
                int(row[0]),
                token.name,
                token.token_prefix,
                token.hashed_secret,
                json.dumps(sorted(token.permissions)),
                json.dumps(sorted(token.allowed_queues)),
                json.dumps(sorted(token.allowed_templates)),
                token.max_concurrency,
                token.expires_at,
                token.created_at,
                token.revoked_at,
                int(token.is_active),
            ),
        )
        self._conn.commit()

    def _row_to_token(self, row: tuple[Any, ...]) -> ApiTokenSpec:
        return ApiTokenSpec(
            token_id=str(row[0]),
            principal_id=str(row[1]),
            name=str(row[2]),
            token_prefix=str(row[3]),
            hashed_secret=str(row[4]),
            permissions=frozenset(json.loads(str(row[5]))),
            allowed_queues=frozenset(json.loads(str(row[6]))),
            allowed_templates=frozenset(json.loads(str(row[7]))),
            max_concurrency=int(row[8]) if row[8] is not None else None,
            expires_at=str(row[9]) if row[9] is not None else None,
            created_at=str(row[10]),
            revoked_at=str(row[11]) if row[11] is not None else None,
            is_active=bool(row[12]),
        )

    def get_api_token_by_prefix(self, token_prefix: str) -> ApiTokenSpec | None:
        """Look up an API token by prefix in SQLite."""
        row = self._conn.execute(
            """
            SELECT t.token_id, p.principal_id, t.name, t.token_prefix, t.hashed_secret,
                   t.permissions_json, t.allowed_queues_json, t.allowed_templates_json,
                   t.max_concurrency, t.expires_at, t.created_at, t.revoked_at, t.is_active
            FROM hxq_api_tokens t
            JOIN hxq_rbac_principals p ON p.id = t.principal_pk
            WHERE t.token_prefix = ?
            """,
            (token_prefix,),
        ).fetchone()
        return self._row_to_token(row) if row is not None else None

    def list_api_tokens(self, principal_id: str | None = None) -> list[ApiTokenSpec]:
        """List API tokens in SQLite ordered by created_at descending."""
        base_sql = """
            SELECT t.token_id, p.principal_id, t.name, t.token_prefix, t.hashed_secret,
                   t.permissions_json, t.allowed_queues_json, t.allowed_templates_json,
                   t.max_concurrency, t.expires_at, t.created_at, t.revoked_at, t.is_active
            FROM hxq_api_tokens t
            JOIN hxq_rbac_principals p ON p.id = t.principal_pk
        """
        if principal_id is not None:
            rows = self._conn.execute(
                base_sql + " WHERE p.principal_id = ? ORDER BY t.created_at DESC",
                (principal_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                base_sql + " ORDER BY t.created_at DESC"
            ).fetchall()
        return [self._row_to_token(r) for r in rows]

    def revoke_api_token(self, token_id: str, revoked_at: str) -> bool:
        """Revoke an API token in SQLite."""
        cur = self._conn.execute(
            """
            UPDATE hxq_api_tokens
            SET is_active = 0, revoked_at = ?
            WHERE token_id = ? AND is_active = 1
            """,
            (revoked_at, token_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def record_audit_event(self, entry: AuditLogEntry) -> None:
        """Append an audit log entry in SQLite."""
        self._conn.execute(
            """
            INSERT INTO hxq_audit_log (
                event_id, timestamp, actor_id, action, resource_type,
                resource_id, outcome, reason, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.event_id,
                entry.timestamp,
                entry.actor_id,
                entry.action,
                entry.resource_type,
                entry.resource_id,
                entry.outcome,
                entry.reason,
                json.dumps(entry.metadata, sort_keys=True),
            ),
        )
        self._conn.commit()

    def list_audit_events(
        self, actor_id: str | None = None, limit: int = 100
    ) -> list[AuditLogEntry]:
        """Query recent audit log entries from SQLite."""
        if actor_id is not None:
            rows = self._conn.execute(
                """
                SELECT event_id, timestamp, actor_id, action, resource_type,
                       resource_id, outcome, reason, metadata_json
                FROM hxq_audit_log
                WHERE actor_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (actor_id, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT event_id, timestamp, actor_id, action, resource_type,
                       resource_id, outcome, reason, metadata_json
                FROM hxq_audit_log
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            AuditLogEntry(
                event_id=str(r[0]),
                timestamp=str(r[1]),
                actor_id=str(r[2]),
                action=str(r[3]),
                resource_type=str(r[4]),
                resource_id=str(r[5]),
                outcome=str(r[6]),
                reason=str(r[7] or ""),
                metadata=json.loads(str(r[8])),
            )
            for r in rows
        ]

    def create_cli_session(self, session: CliSessionRecord) -> None:
        """Persist an authenticated CLI/workstation session in SQLite."""
        row = self._conn.execute(
            "SELECT id FROM hxq_rbac_principals WHERE principal_id = ?",
            (session.principal_id,),
        ).fetchone()
        if row is None:
            msg = f"Unknown principal_id: {session.principal_id}"
            raise KeyError(msg)
        self._conn.execute(
            """
            INSERT INTO hxq_cli_sessions (
                session_id, principal_pk, device_label, os_name, client_ip, jti,
                status, issued_at, expires_at, last_seen_at, revoked_at, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session.session_id,
                int(row[0]),
                session.device_label,
                session.os_name,
                session.client_ip,
                session.jti,
                session.status,
                session.issued_at,
                session.expires_at,
                session.last_seen_at,
                session.revoked_at,
                int(session.is_active),
            ),
        )
        self._conn.commit()

    def list_cli_sessions(
        self, principal_id: str | None = None, *, include_revoked: bool = False
    ) -> list[CliSessionRecord]:
        """List CLI sessions for a principal (or all when principal_id is None) in SQLite."""
        sql = """
            SELECT s.session_id, p.principal_id, s.device_label, s.os_name, s.client_ip,
                   s.jti, s.status, s.issued_at, s.expires_at, s.last_seen_at,
                   s.revoked_at, s.is_active
            FROM hxq_cli_sessions s
            JOIN hxq_rbac_principals p ON p.id = s.principal_pk
            WHERE 1 = 1
        """
        params: list[Any] = []
        if principal_id is not None:
            sql += " AND p.principal_id = ?"
            params.append(principal_id)
        if not include_revoked:
            sql += " AND s.status != 'revoked'"
        sql += " ORDER BY s.issued_at DESC"
        rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [
            CliSessionRecord(
                session_id=str(r[0]),
                principal_id=str(r[1]),
                device_label=str(r[2]),
                os_name=str(r[3]),
                client_ip=str(r[4]),
                jti=str(r[5]),
                status=str(r[6]),
                issued_at=str(r[7]),
                expires_at=str(r[8]),
                last_seen_at=str(r[9]),
                revoked_at=str(r[10]) if r[10] is not None else None,
                is_active=bool(r[11]),
            )
            for r in rows
        ]

    def suspend_cli_session(
        self, session_id: str, principal_id: str | None = None
    ) -> bool:
        """Suspend an active CLI session in SQLite."""
        if principal_id is not None:
            cur = self._conn.execute(
                """
                UPDATE hxq_cli_sessions
                SET status = 'suspended', is_active = 0
                WHERE session_id = ? AND status = 'active'
                  AND principal_pk = (SELECT id FROM hxq_rbac_principals WHERE principal_id = ?)
                """,
                (session_id, principal_id),
            )
        else:
            cur = self._conn.execute(
                """
                UPDATE hxq_cli_sessions
                SET status = 'suspended', is_active = 0
                WHERE session_id = ? AND status = 'active'
                """,
                (session_id,),
            )
        self._conn.commit()
        return cur.rowcount > 0

    def resume_cli_session(
        self, session_id: str, principal_id: str | None = None
    ) -> bool:
        """Resume a suspended CLI session in SQLite."""
        if principal_id is not None:
            cur = self._conn.execute(
                """
                UPDATE hxq_cli_sessions
                SET status = 'active', is_active = 1
                WHERE session_id = ? AND status = 'suspended'
                  AND principal_pk = (SELECT id FROM hxq_rbac_principals WHERE principal_id = ?)
                """,
                (session_id, principal_id),
            )
        else:
            cur = self._conn.execute(
                """
                UPDATE hxq_cli_sessions
                SET status = 'active', is_active = 1
                WHERE session_id = ? AND status = 'suspended'
                """,
                (session_id,),
            )
        self._conn.commit()
        return cur.rowcount > 0

    def revoke_cli_session(
        self, session_id: str, principal_id: str | None, revoked_at: str
    ) -> bool:
        """Revoke a single CLI session in SQLite."""
        if principal_id is not None:
            cur = self._conn.execute(
                """
                UPDATE hxq_cli_sessions
                SET status = 'revoked', is_active = 0, revoked_at = ?
                WHERE session_id = ? AND status != 'revoked'
                  AND principal_pk = (SELECT id FROM hxq_rbac_principals WHERE principal_id = ?)
                """,
                (revoked_at, session_id, principal_id),
            )
        else:
            cur = self._conn.execute(
                """
                UPDATE hxq_cli_sessions
                SET status = 'revoked', is_active = 0, revoked_at = ?
                WHERE session_id = ? AND status != 'revoked'
                """,
                (revoked_at, session_id),
            )
        self._conn.commit()
        return cur.rowcount > 0

    def revoke_all_cli_sessions(self, principal_id: str, revoked_at: str) -> int:
        """Revoke all non-revoked CLI sessions for principal_id in SQLite."""
        cur = self._conn.execute(
            """
            UPDATE hxq_cli_sessions
            SET status = 'revoked', is_active = 0, revoked_at = ?
            WHERE status != 'revoked'
              AND principal_pk = (SELECT id FROM hxq_rbac_principals WHERE principal_id = ?)
            """,
            (revoked_at, principal_id),
        )
        self._conn.commit()
        return int(cur.rowcount or 0)

    def is_jti_revoked(self, jti: str) -> bool:
        """Return True if a JWT jti belongs to a suspended or revoked session in SQLite."""
        row = self._conn.execute(
            "SELECT status, is_active FROM hxq_cli_sessions WHERE jti = ?",
            (jti,),
        ).fetchone()
        return row is not None and (str(row[0]) != "active" or not bool(row[1]))


__all__ = ["SqliteRbacPolicyAdapter"]
