"""Unit test for 0001_initial_rbac migration metadata."""

from __future__ import annotations

import importlib

from hexaqueue_dashboard.adapters.migrations.versions import (
    __name__ as _pkg,  # noqa: F401
)


def test_0001_initial_rbac_revision_metadata() -> None:
    """Verify revision ID and upgrade/downgrade callables exist."""
    mod = importlib.import_module(
        "hexaqueue_dashboard.adapters.migrations.versions.0001_initial_rbac"
    )
    assert mod.revision == "0001_initial_rbac"
    assert callable(mod.upgrade)
    assert callable(mod.downgrade)
