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

from hexaqueue_core.domain.rbac import ApiTokenSpec, AuditLogEntry, CliSessionRecord
from hexaqueue_core.utils.imports import require_dependency
from hexaqueue_dashboard.adapters.rbac_schema import run_rbac_migrations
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
        self._tokens: dict[str, ApiTokenSpec] = {}
        self._audit_log: list[AuditLogEntry] = []
        self._cli_sessions: dict[str, CliSessionRecord] = {}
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

    def create_api_token(self, token: ApiTokenSpec) -> None:
        """Persist a scoped API token in memory."""
        if token.principal_id not in self._store:
            msg = f"Unknown principal_id: {token.principal_id}"
            raise KeyError(msg)
        self._tokens[token.token_id] = token

    def get_api_token_by_prefix(self, token_prefix: str) -> ApiTokenSpec | None:
        """Look up an API token by its prefix in memory."""
        for token in self._tokens.values():
            if token.token_prefix == token_prefix:
                return token
        return None

    def list_api_tokens(self, principal_id: str | None = None) -> list[ApiTokenSpec]:
        """List API tokens sorted by created_at descending."""
        items = [
            t
            for t in self._tokens.values()
            if principal_id is None or t.principal_id == principal_id
        ]
        return sorted(items, key=lambda t: t.created_at, reverse=True)

    def revoke_api_token(self, token_id: str, revoked_at: str) -> bool:
        """Revoke an API token in memory."""
        existing = self._tokens.get(token_id)
        if existing is None or not existing.is_active:
            return False
        self._tokens[token_id] = existing.model_copy(
            update={"is_active": False, "revoked_at": revoked_at}
        )
        return True

    def record_audit_event(self, entry: AuditLogEntry) -> None:
        """Append an audit log entry in memory."""
        self._audit_log.append(entry)

    def list_audit_events(
        self, actor_id: str | None = None, limit: int = 100
    ) -> list[AuditLogEntry]:
        """Return recent audit log entries most-recent first."""
        items = [
            e for e in self._audit_log if actor_id is None or e.actor_id == actor_id
        ]
        return list(reversed(items))[:limit]

    def create_cli_session(self, session: CliSessionRecord) -> None:
        """Persist an authenticated CLI/workstation session in memory."""
        if session.principal_id not in self._store:
            msg = f"Unknown principal_id: {session.principal_id}"
            raise KeyError(msg)
        self._cli_sessions[session.session_id] = session

    def list_cli_sessions(
        self, principal_id: str | None = None, *, include_revoked: bool = False
    ) -> list[CliSessionRecord]:
        """List CLI sessions for a principal (or all when principal_id is None)."""
        items = [
            s
            for s in self._cli_sessions.values()
            if (principal_id is None or s.principal_id == principal_id)
            and (include_revoked or s.status != "revoked")
        ]
        return sorted(items, key=lambda s: s.issued_at, reverse=True)

    def suspend_cli_session(
        self, session_id: str, principal_id: str | None = None
    ) -> bool:
        """Suspend an active CLI session in memory."""
        existing = self._cli_sessions.get(session_id)
        if (
            existing is None
            or (principal_id is not None and existing.principal_id != principal_id)
            or existing.status != "active"
        ):
            return False
        self._cli_sessions[session_id] = existing.model_copy(
            update={"status": "suspended", "is_active": False}
        )
        return True

    def resume_cli_session(
        self, session_id: str, principal_id: str | None = None
    ) -> bool:
        """Resume a suspended CLI session in memory."""
        existing = self._cli_sessions.get(session_id)
        if (
            existing is None
            or (principal_id is not None and existing.principal_id != principal_id)
            or existing.status != "suspended"
        ):
            return False
        self._cli_sessions[session_id] = existing.model_copy(
            update={"status": "active", "is_active": True}
        )
        return True

    def revoke_cli_session(
        self, session_id: str, principal_id: str | None, revoked_at: str
    ) -> bool:
        """Revoke a CLI session in memory."""
        existing = self._cli_sessions.get(session_id)
        if (
            existing is None
            or (principal_id is not None and existing.principal_id != principal_id)
            or existing.status == "revoked"
        ):
            return False
        self._cli_sessions[session_id] = existing.model_copy(
            update={"status": "revoked", "is_active": False, "revoked_at": revoked_at}
        )
        return True

    def revoke_all_cli_sessions(self, principal_id: str, revoked_at: str) -> int:
        """Revoke all non-revoked CLI sessions for a principal in memory."""
        count = 0
        for sid, existing in list(self._cli_sessions.items()):
            if existing.principal_id == principal_id and existing.status != "revoked":
                self._cli_sessions[sid] = existing.model_copy(
                    update={
                        "status": "revoked",
                        "is_active": False,
                        "revoked_at": revoked_at,
                    }
                )
                count += 1
        return count

    def is_jti_revoked(self, jti: str) -> bool:
        """Return True if a JWT jti belongs to a suspended or revoked CLI session."""
        return any(
            s.jti == jti and (not s.is_active or s.status != "active")
            for s in self._cli_sessions.values()
        )


class SqliteRbacPolicyAdapter(RbacPolicyPort):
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
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS hxq_rbac_permissions (
                    id NUMBER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    permission_name VARCHAR2(128) NOT NULL UNIQUE,
                    description VARCHAR2(256) DEFAULT '' NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS hxq_rbac_role_permissions (
                    role_pk NUMBER NOT NULL
                        REFERENCES hxq_rbac_roles(id) ON DELETE CASCADE,
                    permission_pk NUMBER NOT NULL
                        REFERENCES hxq_rbac_permissions(id) ON DELETE CASCADE,
                    CONSTRAINT uq_hxq_role_permission UNIQUE (role_pk, permission_pk)
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS hxq_api_tokens (
                    id NUMBER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    token_id VARCHAR2(64) NOT NULL UNIQUE,
                    principal_pk NUMBER NOT NULL
                        REFERENCES hxq_rbac_principals(id) ON DELETE CASCADE,
                    name VARCHAR2(128) NOT NULL,
                    token_prefix VARCHAR2(32) NOT NULL UNIQUE,
                    hashed_secret VARCHAR2(512) NOT NULL,
                    permissions_json CLOB NOT NULL,
                    allowed_queues_json CLOB NOT NULL,
                    allowed_templates_json CLOB NOT NULL,
                    max_concurrency NUMBER,
                    expires_at VARCHAR2(64),
                    created_at VARCHAR2(64) NOT NULL,
                    revoked_at VARCHAR2(64),
                    is_active NUMBER(1) NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS hxq_audit_log (
                    id NUMBER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    event_id VARCHAR2(64) NOT NULL UNIQUE,
                    timestamp VARCHAR2(64) NOT NULL,
                    actor_id VARCHAR2(128) NOT NULL,
                    action VARCHAR2(128) NOT NULL,
                    resource_type VARCHAR2(64) NOT NULL,
                    resource_id VARCHAR2(256) NOT NULL,
                    outcome VARCHAR2(16) NOT NULL,
                    reason VARCHAR2(512) DEFAULT '' NOT NULL,
                    metadata_json CLOB NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS hxq_cli_sessions (
                    id NUMBER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    session_id VARCHAR2(64) NOT NULL UNIQUE,
                    principal_pk NUMBER NOT NULL
                        REFERENCES hxq_rbac_principals(id) ON DELETE CASCADE,
                    device_label VARCHAR2(256) NOT NULL,
                    os_name VARCHAR2(128) DEFAULT 'unknown' NOT NULL,
                    client_ip VARCHAR2(64) DEFAULT 'unknown' NOT NULL,
                    jti VARCHAR2(128) NOT NULL UNIQUE,
                    status VARCHAR2(16) DEFAULT 'active' NOT NULL,
                    issued_at VARCHAR2(64) NOT NULL,
                    expires_at VARCHAR2(64) NOT NULL,
                    last_seen_at VARCHAR2(64) NOT NULL,
                    revoked_at VARCHAR2(64),
                    is_active NUMBER(1) NOT NULL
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

    def create_api_token(self, token: ApiTokenSpec) -> None:
        """Persist a scoped API token in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT id FROM hxq_rbac_principals WHERE principal_id = :1",
                    (token.principal_id,),
                )
                row = cur.fetchone()
                if row is None:
                    msg = f"Unknown principal_id: {token.principal_id}"
                    raise KeyError(msg)
                cur.execute(
                    """
                    INSERT INTO hxq_api_tokens (
                        token_id, principal_pk, name, token_prefix, hashed_secret,
                        permissions_json, allowed_queues_json, allowed_templates_json,
                        max_concurrency, expires_at, created_at, revoked_at, is_active
                    ) VALUES (:1, :2, :3, :4, :5, :6, :7, :8, :9, :10, :11, :12, :13)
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
                conn.commit()
            finally:
                cur.close()
        finally:
            conn.close()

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
        """Look up an API token by prefix in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    SELECT t.token_id, p.principal_id, t.name, t.token_prefix, t.hashed_secret,
                           t.permissions_json, t.allowed_queues_json, t.allowed_templates_json,
                           t.max_concurrency, t.expires_at, t.created_at, t.revoked_at, t.is_active
                    FROM hxq_api_tokens t
                    JOIN hxq_rbac_principals p ON p.id = t.principal_pk
                    WHERE t.token_prefix = :1
                    """,
                    (token_prefix,),
                )
                row = cur.fetchone()
                return self._row_to_token(row) if row is not None else None
            finally:
                cur.close()
        finally:
            conn.close()

    def list_api_tokens(self, principal_id: str | None = None) -> list[ApiTokenSpec]:
        """List API tokens from Oracle ADB ordered by created_at descending."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                base_sql = """
                    SELECT t.token_id, p.principal_id, t.name, t.token_prefix, t.hashed_secret,
                           t.permissions_json, t.allowed_queues_json, t.allowed_templates_json,
                           t.max_concurrency, t.expires_at, t.created_at, t.revoked_at, t.is_active
                    FROM hxq_api_tokens t
                    JOIN hxq_rbac_principals p ON p.id = t.principal_pk
                """
                if principal_id is not None:
                    cur.execute(
                        base_sql
                        + " WHERE p.principal_id = :1 ORDER BY t.created_at DESC",
                        (principal_id,),
                    )
                else:
                    cur.execute(base_sql + " ORDER BY t.created_at DESC")
                return [self._row_to_token(r) for r in cur.fetchall()]
            finally:
                cur.close()
        finally:
            conn.close()

    def revoke_api_token(self, token_id: str, revoked_at: str) -> bool:
        """Revoke an API token in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    UPDATE hxq_api_tokens
                    SET is_active = 0, revoked_at = :1
                    WHERE token_id = :2 AND is_active = 1
                    """,
                    (revoked_at, token_id),
                )
                conn.commit()
                return bool(cur.rowcount and cur.rowcount > 0)
            finally:
                cur.close()
        finally:
            conn.close()

    def record_audit_event(self, entry: AuditLogEntry) -> None:
        """Append an audit log entry in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    INSERT INTO hxq_audit_log (
                        event_id, timestamp, actor_id, action, resource_type,
                        resource_id, outcome, reason, metadata_json
                    ) VALUES (:1, :2, :3, :4, :5, :6, :7, :8, :9)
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
                conn.commit()
            finally:
                cur.close()
        finally:
            conn.close()

    def list_audit_events(
        self, actor_id: str | None = None, limit: int = 100
    ) -> list[AuditLogEntry]:
        """Query recent audit log entries from Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                if actor_id is not None:
                    cur.execute(
                        """
                        SELECT event_id, timestamp, actor_id, action, resource_type,
                               resource_id, outcome, reason, metadata_json
                        FROM hxq_audit_log
                        WHERE actor_id = :1
                        ORDER BY id DESC
                        FETCH FIRST :2 ROWS ONLY
                        """,
                        (actor_id, limit),
                    )
                else:
                    cur.execute(
                        """
                        SELECT event_id, timestamp, actor_id, action, resource_type,
                               resource_id, outcome, reason, metadata_json
                        FROM hxq_audit_log
                        ORDER BY id DESC
                        FETCH FIRST :1 ROWS ONLY
                        """,
                        (limit,),
                    )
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
                    for r in cur.fetchall()
                ]
            finally:
                cur.close()
        finally:
            conn.close()

    def create_cli_session(self, session: CliSessionRecord) -> None:
        """Persist an authenticated CLI/workstation session in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT id FROM hxq_rbac_principals WHERE principal_id = :1",
                    (session.principal_id,),
                )
                row = cur.fetchone()
                if row is None:
                    msg = f"Unknown principal_id: {session.principal_id}"
                    raise KeyError(msg)
                cur.execute(
                    """
                    INSERT INTO hxq_cli_sessions (
                        session_id, principal_pk, device_label, os_name, client_ip, jti,
                        status, issued_at, expires_at, last_seen_at, revoked_at, is_active
                    ) VALUES (:1, :2, :3, :4, :5, :6, :7, :8, :9, :10, :11, :12)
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
                conn.commit()
            finally:
                cur.close()
        finally:
            conn.close()

    def list_cli_sessions(
        self, principal_id: str | None = None, *, include_revoked: bool = False
    ) -> list[CliSessionRecord]:
        """List CLI sessions for a principal (or all when principal_id is None) in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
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
                    sql += " AND p.principal_id = :1"
                    params.append(principal_id)
                if not include_revoked:
                    sql += " AND s.status != 'revoked'"
                sql += " ORDER BY s.issued_at DESC"
                cur.execute(sql, tuple(params))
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
                    for r in cur.fetchall()
                ]
            finally:
                cur.close()
        finally:
            conn.close()

    def suspend_cli_session(
        self, session_id: str, principal_id: str | None = None
    ) -> bool:
        """Suspend an active CLI session in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                if principal_id is not None:
                    cur.execute(
                        """
                        UPDATE hxq_cli_sessions
                        SET status = 'suspended', is_active = 0
                        WHERE session_id = :1 AND status = 'active'
                          AND principal_pk = (SELECT id FROM hxq_rbac_principals WHERE principal_id = :2)
                        """,
                        (session_id, principal_id),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE hxq_cli_sessions
                        SET status = 'suspended', is_active = 0
                        WHERE session_id = :1 AND status = 'active'
                        """,
                        (session_id,),
                    )
                conn.commit()
                return bool(cur.rowcount and cur.rowcount > 0)
            finally:
                cur.close()
        finally:
            conn.close()

    def resume_cli_session(
        self, session_id: str, principal_id: str | None = None
    ) -> bool:
        """Resume a suspended CLI session in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                if principal_id is not None:
                    cur.execute(
                        """
                        UPDATE hxq_cli_sessions
                        SET status = 'active', is_active = 1
                        WHERE session_id = :1 AND status = 'suspended'
                          AND principal_pk = (SELECT id FROM hxq_rbac_principals WHERE principal_id = :2)
                        """,
                        (session_id, principal_id),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE hxq_cli_sessions
                        SET status = 'active', is_active = 1
                        WHERE session_id = :1 AND status = 'suspended'
                        """,
                        (session_id,),
                    )
                conn.commit()
                return bool(cur.rowcount and cur.rowcount > 0)
            finally:
                cur.close()
        finally:
            conn.close()

    def revoke_cli_session(
        self, session_id: str, principal_id: str | None, revoked_at: str
    ) -> bool:
        """Revoke a single CLI session in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                if principal_id is not None:
                    cur.execute(
                        """
                        UPDATE hxq_cli_sessions
                        SET status = 'revoked', is_active = 0, revoked_at = :1
                        WHERE session_id = :2 AND status != 'revoked'
                          AND principal_pk = (SELECT id FROM hxq_rbac_principals WHERE principal_id = :3)
                        """,
                        (revoked_at, session_id, principal_id),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE hxq_cli_sessions
                        SET status = 'revoked', is_active = 0, revoked_at = :1
                        WHERE session_id = :2 AND status != 'revoked'
                        """,
                        (revoked_at, session_id),
                    )
                conn.commit()
                return bool(cur.rowcount and cur.rowcount > 0)
            finally:
                cur.close()
        finally:
            conn.close()

    def revoke_all_cli_sessions(self, principal_id: str, revoked_at: str) -> int:
        """Revoke all non-revoked CLI sessions for principal_id in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    UPDATE hxq_cli_sessions
                    SET status = 'revoked', is_active = 0, revoked_at = :1
                    WHERE status != 'revoked'
                      AND principal_pk = (SELECT id FROM hxq_rbac_principals WHERE principal_id = :2)
                    """,
                    (revoked_at, principal_id),
                )
                conn.commit()
                return int(cur.rowcount or 0)
            finally:
                cur.close()
        finally:
            conn.close()

    def is_jti_revoked(self, jti: str) -> bool:
        """Return True if a JWT jti belongs to a suspended or revoked session in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT status, is_active FROM hxq_cli_sessions WHERE jti = :1",
                    (jti,),
                )
                row = cur.fetchone()
                return row is not None and (str(row[0]) != "active" or not bool(row[1]))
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
