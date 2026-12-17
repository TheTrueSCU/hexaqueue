"""Oracle ADB API token, audit log, and CLI session operations mixin.

Notes/Architectural Intent:
    Separates token, audit, and CLI session persistence from principal and
    external identity CRUD in ``OracleAdbRbacPolicyAdapter``.
"""

from __future__ import annotations

import json
from typing import Any

from hexaqueue_core.domain.rbac import ApiTokenSpec, AuditLogEntry, CliSessionRecord


class _OracleTokensSessionsMixin:
    """Mixin providing Oracle ADB persistence for tokens, audit logs, and CLI sessions."""

    def _connect(self) -> Any:
        raise NotImplementedError

    def _ensure_schema(self, conn: Any) -> None:
        raise NotImplementedError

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


__all__ = ["_OracleTokensSessionsMixin"]
