"""Add RBAC permissions M:N, scoped API tokens, and audit ledger tables.

Revision ID: 0002_rbac_permissions_tokens_audit
Revises: 0001_initial_rbac
Create Date: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_rbac_permissions_tokens_audit"
down_revision = "0001_initial_rbac"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create normalized permissions, role-permissions, API tokens, and audit log tables."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("hxq_rbac_permissions"):
        op.create_table(
            "hxq_rbac_permissions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("permission_name", sa.String(128), nullable=False, unique=True),
            sa.Column("description", sa.String(256), nullable=False, server_default=""),
        )

    if not inspector.has_table("hxq_rbac_role_permissions"):
        op.create_table(
            "hxq_rbac_role_permissions",
            sa.Column(
                "role_pk",
                sa.Integer(),
                sa.ForeignKey("hxq_rbac_roles.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "permission_pk",
                sa.Integer(),
                sa.ForeignKey("hxq_rbac_permissions.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.UniqueConstraint(
                "role_pk", "permission_pk", name="uq_hxq_role_permission"
            ),
        )

    if not inspector.has_table("hxq_api_tokens"):
        op.create_table(
            "hxq_api_tokens",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("token_id", sa.String(64), nullable=False, unique=True),
            sa.Column(
                "principal_pk",
                sa.Integer(),
                sa.ForeignKey("hxq_rbac_principals.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("token_prefix", sa.String(32), nullable=False, unique=True),
            sa.Column("hashed_secret", sa.String(512), nullable=False),
            sa.Column("permissions_json", sa.Text(), nullable=False),
            sa.Column("allowed_queues_json", sa.Text(), nullable=False),
            sa.Column("allowed_templates_json", sa.Text(), nullable=False),
            sa.Column("max_concurrency", sa.Integer(), nullable=True),
            sa.Column("expires_at", sa.String(64), nullable=True),
            sa.Column("created_at", sa.String(64), nullable=False),
            sa.Column("revoked_at", sa.String(64), nullable=True),
            sa.Column("is_active", sa.Integer(), nullable=False),
        )

    if not inspector.has_table("hxq_audit_log"):
        op.create_table(
            "hxq_audit_log",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("event_id", sa.String(64), nullable=False, unique=True),
            sa.Column("timestamp", sa.String(64), nullable=False),
            sa.Column("actor_id", sa.String(128), nullable=False),
            sa.Column("action", sa.String(128), nullable=False),
            sa.Column("resource_type", sa.String(64), nullable=False),
            sa.Column("resource_id", sa.String(256), nullable=False),
            sa.Column("outcome", sa.String(16), nullable=False),
            sa.Column("reason", sa.String(512), nullable=False, server_default=""),
            sa.Column("metadata_json", sa.Text(), nullable=False),
        )


def downgrade() -> None:
    """Drop permissions, role-permissions, API tokens, and audit log tables."""
    op.drop_table("hxq_audit_log")
    op.drop_table("hxq_api_tokens")
    op.drop_table("hxq_rbac_role_permissions")
    op.drop_table("hxq_rbac_permissions")
