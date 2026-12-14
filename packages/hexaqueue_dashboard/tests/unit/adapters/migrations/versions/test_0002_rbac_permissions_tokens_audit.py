"""Unit test for 0002_rbac_permissions_tokens_audit migration metadata."""

from __future__ import annotations

import importlib


def test_0002_rbac_permissions_tokens_audit_revision_metadata() -> None:
    """Verify revision ID, down_revision, and upgrade/downgrade callables exist."""
    mod = importlib.import_module(
        "hexaqueue_dashboard.adapters.migrations.versions.0002_rbac_permissions_tokens_audit"
    )
    assert mod.revision == "0002_rbac_permissions_tokens_audit"
    assert mod.down_revision == "0001_initial_rbac"
    assert callable(mod.upgrade)
    assert callable(mod.downgrade)
