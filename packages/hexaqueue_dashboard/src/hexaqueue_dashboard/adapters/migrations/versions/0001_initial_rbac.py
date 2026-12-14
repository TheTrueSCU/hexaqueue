"""Initial RBAC principals, roles, and external identities schema.

Revision ID: 0001_initial_rbac
Revises:
Create Date: 2026-12-13
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_initial_rbac"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create baseline RBAC tables if not already present."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("hxq_rbac_principals"):
        op.create_table(
            "hxq_rbac_principals",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("principal_id", sa.String(128), nullable=False, unique=True),
            sa.Column("hashed_secret", sa.String(512), nullable=False),
            sa.Column("permissions_json", sa.Text(), nullable=False),
            sa.Column("is_active", sa.Integer(), nullable=False),
        )

    if not inspector.has_table("hxq_rbac_roles"):
        op.create_table(
            "hxq_rbac_roles",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("role_name", sa.String(64), nullable=False, unique=True),
        )

    if not inspector.has_table("hxq_rbac_principal_roles"):
        op.create_table(
            "hxq_rbac_principal_roles",
            sa.Column(
                "principal_pk",
                sa.Integer(),
                sa.ForeignKey("hxq_rbac_principals.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "role_pk",
                sa.Integer(),
                sa.ForeignKey("hxq_rbac_roles.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.UniqueConstraint(
                "principal_pk", "role_pk", name="uq_hxq_principal_role"
            ),
        )

    if not inspector.has_table("hxq_principal_external_identities"):
        op.create_table(
            "hxq_principal_external_identities",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "principal_pk",
                sa.Integer(),
                sa.ForeignKey("hxq_rbac_principals.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("provider", sa.String(64), nullable=False),
            sa.Column("external_id", sa.String(128), nullable=False),
            sa.Column("external_login", sa.String(256), nullable=False),
            sa.Column("linked_at", sa.String(64), nullable=False),
            sa.UniqueConstraint(
                "provider", "external_id", name="uq_hxq_ext_provider_id"
            ),
            sa.UniqueConstraint(
                "principal_pk", "provider", name="uq_hxq_ext_principal_provider"
            ),
        )


def downgrade() -> None:
    """Drop baseline RBAC tables."""
    op.drop_table("hxq_principal_external_identities")
    op.drop_table("hxq_rbac_principal_roles")
    op.drop_table("hxq_rbac_roles")
    op.drop_table("hxq_rbac_principals")
