"""SQLite mixin implementing team and M:N team membership CRUD (#383)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Literal, cast

from hexaqueue_core.domain.rbac import TeamMembership, TeamSpec


class _SqliteTeamsMixin:
    """Team CRUD methods backed by ``hxq_teams`` and ``hxq_team_memberships``."""

    _conn: sqlite3.Connection

    def create_team(self, team: TeamSpec) -> None:
        """Insert or update a team record in SQLite."""
        created_at = team.created_at or datetime.now(UTC).isoformat()
        self._conn.execute(
            """
            INSERT INTO hxq_teams (team_id, name, description, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(team_id) DO UPDATE SET
                name = excluded.name,
                description = excluded.description
            """,
            (team.team_id, team.name, team.description, created_at),
        )
        self._conn.commit()

    def get_team(self, team_id: str) -> TeamSpec | None:
        """Return a team specification by ID from SQLite, or None."""
        row = self._conn.execute(
            "SELECT team_id, name, description, created_at FROM hxq_teams WHERE team_id = ?",
            (team_id,),
        ).fetchone()
        if row is None:
            return None
        return TeamSpec(
            team_id=str(row[0]),
            name=str(row[1]),
            description=str(row[2] or ""),
            created_at=str(row[3] or ""),
        )

    def list_teams(self) -> list[TeamSpec]:
        """Return all teams sorted by team_id from SQLite."""
        rows = self._conn.execute(
            "SELECT team_id, name, description, created_at FROM hxq_teams ORDER BY team_id"
        ).fetchall()
        return [
            TeamSpec(
                team_id=str(r[0]),
                name=str(r[1]),
                description=str(r[2] or ""),
                created_at=str(r[3] or ""),
            )
            for r in rows
        ]

    def delete_team(self, team_id: str) -> bool:
        """Delete a team and cascade-remove its memberships in SQLite."""
        cur = self._conn.execute(
            "DELETE FROM hxq_teams WHERE team_id = ?",
            (team_id,),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def upsert_team_membership(self, membership: TeamMembership) -> None:
        """Add or update a principal's role within an existing team in SQLite."""
        team_row = self._conn.execute(
            "SELECT id FROM hxq_teams WHERE team_id = ?", (membership.team_id,)
        ).fetchone()
        if team_row is None:
            raise KeyError(f"Team '{membership.team_id}' does not exist.")
        principal_row = self._conn.execute(
            "SELECT id FROM hxq_rbac_principals WHERE principal_id = ?",
            (membership.principal_id,),
        ).fetchone()
        if principal_row is None:
            raise KeyError(f"Principal '{membership.principal_id}' does not exist.")
        created_at = membership.created_at or datetime.now(UTC).isoformat()
        self._conn.execute(
            """
            INSERT INTO hxq_team_memberships (team_pk, principal_pk, role, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(team_pk, principal_pk) DO UPDATE SET
                role = excluded.role
            """,
            (int(team_row[0]), int(principal_row[0]), membership.role, created_at),
        )
        self._conn.commit()

    def remove_team_membership(self, team_id: str, principal_id: str) -> bool:
        """Remove a principal's membership from a team in SQLite."""
        cur = self._conn.execute(
            """
            DELETE FROM hxq_team_memberships
            WHERE team_pk = (SELECT id FROM hxq_teams WHERE team_id = ?)
              AND principal_pk = (SELECT id FROM hxq_rbac_principals WHERE principal_id = ?)
            """,
            (team_id, principal_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def list_team_members(self, team_id: str) -> list[TeamMembership]:
        """Return all memberships belonging to team_id sorted by principal_id."""
        rows = self._conn.execute(
            """
            SELECT t.team_id, p.principal_id, m.role, m.created_at
            FROM hxq_team_memberships m
            JOIN hxq_teams t ON t.id = m.team_pk
            JOIN hxq_rbac_principals p ON p.id = m.principal_pk
            WHERE t.team_id = ?
            ORDER BY p.principal_id
            """,
            (team_id,),
        ).fetchall()
        return [
            TeamMembership(
                team_id=str(r[0]),
                principal_id=str(r[1]),
                role=cast("Literal['lead', 'member']", str(r[2])),
                created_at=str(r[3] or ""),
            )
            for r in rows
        ]

    def list_principal_teams(self, principal_id: str) -> list[TeamMembership]:
        """Return all team memberships for principal_id sorted by team_id."""
        rows = self._conn.execute(
            """
            SELECT t.team_id, p.principal_id, m.role, m.created_at
            FROM hxq_team_memberships m
            JOIN hxq_teams t ON t.id = m.team_pk
            JOIN hxq_rbac_principals p ON p.id = m.principal_pk
            WHERE p.principal_id = ?
            ORDER BY t.team_id
            """,
            (principal_id,),
        ).fetchall()
        return [
            TeamMembership(
                team_id=str(r[0]),
                principal_id=str(r[1]),
                role=cast("Literal['lead', 'member']", str(r[2])),
                created_at=str(r[3] or ""),
            )
            for r in rows
        ]


__all__ = []
