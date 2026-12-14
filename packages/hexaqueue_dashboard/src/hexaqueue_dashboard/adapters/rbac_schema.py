"""SQLAlchemy metadata and hexastack-db migration runner for Hexaqueue RBAC.

Notes/Architectural Intent:
    Defines the canonical relational schema for principals, roles,
    permissions, role-permission M:N grants, external identity links,
    scoped API/bot tokens, and the mutation/authorization audit ledger.
    Migrations are executed via ``hexastack_db.utils.migrations``.
"""

from __future__ import annotations

from pathlib import Path

from hexastack_db.utils.migrations import get_alembic_config, run_upgrade
from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

RBAC_METADATA = MetaData()

hxq_rbac_principals = Table(
    "hxq_rbac_principals",
    RBAC_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("principal_id", String(128), nullable=False, unique=True),
    Column("hashed_secret", String(512), nullable=False),
    Column("permissions_json", Text, nullable=False),
    Column("is_active", Integer, nullable=False),
)

hxq_rbac_roles = Table(
    "hxq_rbac_roles",
    RBAC_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("role_name", String(64), nullable=False, unique=True),
)

hxq_rbac_principal_roles = Table(
    "hxq_rbac_principal_roles",
    RBAC_METADATA,
    Column(
        "principal_pk",
        Integer,
        ForeignKey("hxq_rbac_principals.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "role_pk",
        Integer,
        ForeignKey("hxq_rbac_roles.id", ondelete="CASCADE"),
        nullable=False,
    ),
    UniqueConstraint("principal_pk", "role_pk", name="uq_hxq_principal_role"),
)

hxq_rbac_permissions = Table(
    "hxq_rbac_permissions",
    RBAC_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("permission_name", String(128), nullable=False, unique=True),
    Column("description", String(256), nullable=False, server_default=""),
)

hxq_rbac_role_permissions = Table(
    "hxq_rbac_role_permissions",
    RBAC_METADATA,
    Column(
        "role_pk",
        Integer,
        ForeignKey("hxq_rbac_roles.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column(
        "permission_pk",
        Integer,
        ForeignKey("hxq_rbac_permissions.id", ondelete="CASCADE"),
        nullable=False,
    ),
    UniqueConstraint("role_pk", "permission_pk", name="uq_hxq_role_permission"),
)

hxq_principal_external_identities = Table(
    "hxq_principal_external_identities",
    RBAC_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column(
        "principal_pk",
        Integer,
        ForeignKey("hxq_rbac_principals.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("provider", String(64), nullable=False),
    Column("external_id", String(128), nullable=False),
    Column("external_login", String(256), nullable=False),
    Column("linked_at", String(64), nullable=False),
    UniqueConstraint("provider", "external_id", name="uq_hxq_ext_provider_id"),
    UniqueConstraint("principal_pk", "provider", name="uq_hxq_ext_principal_provider"),
)

hxq_api_tokens = Table(
    "hxq_api_tokens",
    RBAC_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("token_id", String(64), nullable=False, unique=True),
    Column(
        "principal_pk",
        Integer,
        ForeignKey("hxq_rbac_principals.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("name", String(128), nullable=False),
    Column("token_prefix", String(32), nullable=False, unique=True),
    Column("hashed_secret", String(512), nullable=False),
    Column("permissions_json", Text, nullable=False),
    Column("allowed_queues_json", Text, nullable=False),
    Column("allowed_templates_json", Text, nullable=False),
    Column("max_concurrency", Integer, nullable=True),
    Column("expires_at", String(64), nullable=True),
    Column("created_at", String(64), nullable=False),
    Column("revoked_at", String(64), nullable=True),
    Column("is_active", Integer, nullable=False),
)

hxq_audit_log = Table(
    "hxq_audit_log",
    RBAC_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("event_id", String(64), nullable=False, unique=True),
    Column("timestamp", String(64), nullable=False),
    Column("actor_id", String(128), nullable=False),
    Column("action", String(128), nullable=False),
    Column("resource_type", String(64), nullable=False),
    Column("resource_id", String(256), nullable=False),
    Column("outcome", String(16), nullable=False),
    Column("reason", String(512), nullable=False, server_default=""),
    Column("metadata_json", Text, nullable=False),
)

hxq_cli_sessions = Table(
    "hxq_cli_sessions",
    RBAC_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("session_id", String(64), nullable=False, unique=True),
    Column(
        "principal_pk",
        Integer,
        ForeignKey("hxq_rbac_principals.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("device_label", String(256), nullable=False),
    Column("os_name", String(128), nullable=False, server_default="unknown"),
    Column("client_ip", String(64), nullable=False, server_default="unknown"),
    Column("jti", String(128), nullable=False, unique=True),
    Column("status", String(16), nullable=False, server_default="active"),
    Column("issued_at", String(64), nullable=False),
    Column("expires_at", String(64), nullable=False),
    Column("last_seen_at", String(64), nullable=False),
    Column("revoked_at", String(64), nullable=True),
    Column("is_active", Integer, nullable=False),
)

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def run_rbac_migrations(db_url: str, target: str = "head") -> None:
    """Apply Alembic RBAC schema migrations via ``hexastack-db``.

    Args:
        db_url: SQLAlchemy database URL (e.g. ``sqlite:///path/to/rbac.db``).
        target: Alembic revision target (defaults to ``'head'``).
    """
    cfg = get_alembic_config(MIGRATIONS_DIR, db_url=db_url)
    run_upgrade(cfg, revision=target)


__all__ = [
    "hxq_api_tokens",
    "hxq_audit_log",
    "hxq_cli_sessions",
    "hxq_principal_external_identities",
    "hxq_rbac_permissions",
    "hxq_rbac_principal_roles",
    "hxq_rbac_principals",
    "hxq_rbac_role_permissions",
    "hxq_rbac_roles",
    "MIGRATIONS_DIR",
    "RBAC_METADATA",
    "run_rbac_migrations",
]
