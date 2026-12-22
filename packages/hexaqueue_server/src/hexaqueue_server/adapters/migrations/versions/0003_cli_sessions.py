"""Add CLI/workstation sessions ledger table for JWT revocation (#335).

Revision ID: 0003_cli_sessions
Revises: 0002_rbac_permissions_tokens_audit
Create Date: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_cli_sessions"
down_revision = "0002_rbac_permissions_tokens_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create hxq_cli_sessions table if not already present."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("hxq_cli_sessions"):
        op.create_table(
            "hxq_cli_sessions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("session_id", sa.String(64), nullable=False, unique=True),
            sa.Column(
                "principal_pk",
                sa.Integer(),
                sa.ForeignKey("hxq_rbac_principals.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("device_label", sa.String(256), nullable=False),
            sa.Column(
                "os_name", sa.String(128), nullable=False, server_default="unknown"
            ),
            sa.Column(
                "client_ip", sa.String(64), nullable=False, server_default="unknown"
            ),
            sa.Column("jti", sa.String(128), nullable=False, unique=True),
            sa.Column("status", sa.String(16), nullable=False, server_default="active"),
            sa.Column("issued_at", sa.String(64), nullable=False),
            sa.Column("expires_at", sa.String(64), nullable=False),
            sa.Column("last_seen_at", sa.String(64), nullable=False),
            sa.Column("revoked_at", sa.String(64), nullable=True),
            sa.Column("is_active", sa.Integer(), nullable=False),
        )


def downgrade() -> None:
    """Drop hxq_cli_sessions table."""
    op.drop_table("hxq_cli_sessions")
