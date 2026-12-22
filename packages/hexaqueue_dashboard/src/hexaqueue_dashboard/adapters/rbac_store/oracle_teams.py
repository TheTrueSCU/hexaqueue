"""Oracle ADB mixin implementing team and M:N team membership CRUD (#383)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal, cast

from hexaqueue_core.domain.rbac import TeamMembership, TeamSpec


class _OracleTeamsMixin:
    """Team CRUD methods backed by ``hxq_teams`` and ``hxq_team_memberships``."""

    def _connect(self) -> Any:
        raise NotImplementedError

    def _ensure_schema(self, conn: Any) -> None:
        raise NotImplementedError

    def create_team(self, team: TeamSpec) -> None:
        """Insert or update a team record in Oracle ADB."""
        created_at = team.created_at or datetime.now(UTC).isoformat()
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    MERGE INTO hxq_teams t
                    USING (SELECT :team_id AS team_id FROM dual) s
                    ON (t.team_id = s.team_id)
                    WHEN MATCHED THEN
                        UPDATE SET t.name = :name, t.description = :description
                    WHEN NOT MATCHED THEN
                        INSERT (team_id, name, description, created_at)
                        VALUES (:team_id, :name, :description, :created_at)
                    """,
                    {
                        "team_id": team.team_id,
                        "name": team.name,
                        "description": team.description,
                        "created_at": created_at,
                    },
                )
                conn.commit()
            finally:
                cur.close()
        finally:
            conn.close()

    def get_team(self, team_id: str) -> TeamSpec | None:
        """Return a team specification by ID from Oracle ADB, or None."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT team_id, name, description, created_at FROM hxq_teams WHERE team_id = :1",
                    (team_id,),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                return TeamSpec(
                    team_id=str(row[0]),
                    name=str(row[1]),
                    description=str(row[2] or ""),
                    created_at=str(row[3] or ""),
                )
            finally:
                cur.close()
        finally:
            conn.close()

    def list_teams(self) -> list[TeamSpec]:
        """Return all teams sorted by team_id from Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT team_id, name, description, created_at FROM hxq_teams ORDER BY team_id"
                )
                return [
                    TeamSpec(
                        team_id=str(r[0]),
                        name=str(r[1]),
                        description=str(r[2] or ""),
                        created_at=str(r[3] or ""),
                    )
                    for r in cur.fetchall()
                ]
            finally:
                cur.close()
        finally:
            conn.close()

    def delete_team(self, team_id: str) -> bool:
        """Delete a team and cascade-remove its memberships in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute("DELETE FROM hxq_teams WHERE team_id = :1", (team_id,))
                deleted = int(cur.rowcount or 0) > 0
                conn.commit()
                return deleted
            finally:
                cur.close()
        finally:
            conn.close()

    def upsert_team_membership(self, membership: TeamMembership) -> None:
        """Add or update a principal's role within an existing team in Oracle ADB."""
        created_at = membership.created_at or datetime.now(UTC).isoformat()
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT id FROM hxq_teams WHERE team_id = :1", (membership.team_id,)
                )
                team_row = cur.fetchone()
                if team_row is None:
                    raise KeyError(f"Team '{membership.team_id}' does not exist.")
                cur.execute(
                    "SELECT id FROM hxq_rbac_principals WHERE principal_id = :1",
                    (membership.principal_id,),
                )
                principal_row = cur.fetchone()
                if principal_row is None:
                    raise KeyError(
                        f"Principal '{membership.principal_id}' does not exist."
                    )
                cur.execute(
                    """
                    MERGE INTO hxq_team_memberships m
                    USING (SELECT :team_pk AS team_pk, :principal_pk AS principal_pk FROM dual) s
                    ON (m.team_pk = s.team_pk AND m.principal_pk = s.principal_pk)
                    WHEN MATCHED THEN
                        UPDATE SET m.role = :role
                    WHEN NOT MATCHED THEN
                        INSERT (team_pk, principal_pk, role, created_at)
                        VALUES (:team_pk, :principal_pk, :role, :created_at)
                    """,
                    {
                        "team_pk": int(team_row[0]),
                        "principal_pk": int(principal_row[0]),
                        "role": membership.role,
                        "created_at": created_at,
                    },
                )
                conn.commit()
            finally:
                cur.close()
        finally:
            conn.close()

    def remove_team_membership(self, team_id: str, principal_id: str) -> bool:
        """Remove a principal's membership from a team in Oracle ADB."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    DELETE FROM hxq_team_memberships
                    WHERE team_pk = (SELECT id FROM hxq_teams WHERE team_id = :1)
                      AND principal_pk = (SELECT id FROM hxq_rbac_principals WHERE principal_id = :2)
                    """,
                    (team_id, principal_id),
                )
                deleted = int(cur.rowcount or 0) > 0
                conn.commit()
                return deleted
            finally:
                cur.close()
        finally:
            conn.close()

    def list_team_members(self, team_id: str) -> list[TeamMembership]:
        """Return all memberships belonging to team_id sorted by principal_id."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    SELECT t.team_id, p.principal_id, m.role, m.created_at
                    FROM hxq_team_memberships m
                    JOIN hxq_teams t ON t.id = m.team_pk
                    JOIN hxq_rbac_principals p ON p.id = m.principal_pk
                    WHERE t.team_id = :1
                    ORDER BY p.principal_id
                    """,
                    (team_id,),
                )
                return [
                    TeamMembership(
                        team_id=str(r[0]),
                        principal_id=str(r[1]),
                        role=cast("Literal['lead', 'member']", str(r[2])),
                        created_at=str(r[3] or ""),
                    )
                    for r in cur.fetchall()
                ]
            finally:
                cur.close()
        finally:
            conn.close()

    def list_principal_teams(self, principal_id: str) -> list[TeamMembership]:
        """Return all team memberships for principal_id sorted by team_id."""
        conn = self._connect()
        try:
            self._ensure_schema(conn)
            cur = conn.cursor()
            try:
                cur.execute(
                    """
                    SELECT t.team_id, p.principal_id, m.role, m.created_at
                    FROM hxq_team_memberships m
                    JOIN hxq_teams t ON t.id = m.team_pk
                    JOIN hxq_rbac_principals p ON p.id = m.principal_pk
                    WHERE p.principal_id = :1
                    ORDER BY t.team_id
                    """,
                    (principal_id,),
                )
                return [
                    TeamMembership(
                        team_id=str(r[0]),
                        principal_id=str(r[1]),
                        role=cast("Literal['lead', 'member']", str(r[2])),
                        created_at=str(r[3] or ""),
                    )
                    for r in cur.fetchall()
                ]
            finally:
                cur.close()
        finally:
            conn.close()


__all__ = []
