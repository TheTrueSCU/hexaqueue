"""Unit test parity check for RBAC Alembic env.py."""

from __future__ import annotations

from pathlib import Path


def test_rbac_migrations_env_exists() -> None:
    """Verify RBAC Alembic env.py is present and references RBAC_METADATA."""
    env_path = (
        Path(__file__).resolve().parents[4]
        / "src"
        / "hexaqueue_dashboard"
        / "adapters"
        / "migrations"
        / "env.py"
    )
    text = env_path.read_text()
    assert "RBAC_METADATA" in text
