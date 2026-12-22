"""Add first-class teams and M:N team memberships tables (#383).

Revision ID: 0004_teams
Revises: 0003_cli_sessions
Create Date: 2026-12-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_teams"
down_revision = "0003_cli_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create hxq_teams and hxq_team_memberships tables if not already present."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("hxq_teams"):
        op.create_table(
            "hxq_teams",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("team_id", sa.String(128), nullable=False, unique=True),
            sa.Column("name", sa.String(256), nullable=False),
            sa.Column(
                "description", sa.String(1024), nullable=False, server_default=""
            ),
            sa.Column("created_at", sa.String(64), nullable=False),
        )
    if not inspector.has_table("hxq_team_memberships"):
        op.create_table(
            "hxq_team_memberships",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "team_pk",
                sa.Integer(),
                sa.ForeignKey("hxq_teams.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "principal_pk",
                sa.Integer(),
                sa.ForeignKey("hxq_rbac_principals.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("role", sa.String(32), nullable=False, server_default="member"),
            sa.Column("created_at", sa.String(64), nullable=False),
            sa.UniqueConstraint(
                "team_pk", "principal_pk", name="uq_hxq_team_membership_team_principal"
            ),
        )


def downgrade() -> None:
    """Drop hxq_team_memberships and hxq_teams tables."""
    op.drop_table("hxq_team_memberships")
    op.drop_table("hxq_teams")
