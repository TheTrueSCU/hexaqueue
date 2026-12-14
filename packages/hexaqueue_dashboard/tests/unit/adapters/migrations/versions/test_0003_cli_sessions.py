"""Unit test for 0003_cli_sessions migration metadata."""

from __future__ import annotations

import importlib


def test_0003_cli_sessions_revision_metadata() -> None:
    """Verify revision ID, down_revision, and upgrade/downgrade callables exist."""
    mod = importlib.import_module(
        "hexaqueue_dashboard.adapters.migrations.versions.0003_cli_sessions"
    )
    assert mod.revision == "0003_cli_sessions"
    assert mod.down_revision == "0002_rbac_permissions_tokens_audit"
    assert callable(mod.upgrade)
    assert callable(mod.downgrade)
