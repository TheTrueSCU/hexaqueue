"""Hexastack-generated Alembic env.py.

Edit target_metadata to include your application's DeclarativeBase.metadata.
"""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# ---------------------------------------------------------------------------
# User configuration: import your HexastackBase (or DeclarativeBase) here
# and assign its metadata to target_metadata so autogenerate can detect changes.
#
# Example:
#   from myapp.models import HexastackBase
#   target_metadata = HexastackBase.metadata
# ---------------------------------------------------------------------------
from hexaqueue_dashboard.adapters.rbac_schema import RBAC_METADATA

target_metadata = RBAC_METADATA

config = context.config

# Respect sqlalchemy.url passed programmatically via get_alembic_config(db_url=...),
# falling back to DATABASE_URL env var or default sqlite path.
existing_url = config.get_main_option("sqlalchemy.url")
if not existing_url:
    db_url = os.environ.get("DATABASE_URL", "sqlite:///hexastack.db")
    config.set_main_option("sqlalchemy.url", db_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (SQL script output)."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode (direct database connection)."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
