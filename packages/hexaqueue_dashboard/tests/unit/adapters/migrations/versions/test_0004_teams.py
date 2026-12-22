"""Unit test for 0004_teams migration metadata."""

from __future__ import annotations

import importlib


def test_0004_teams_revision_metadata() -> None:
    """Verify revision ID, down_revision, and upgrade/downgrade callables exist."""
    mod = importlib.import_module(
        "hexaqueue_dashboard.adapters.migrations.versions.0004_teams"
    )
    assert mod.revision == "0004_teams"
    assert mod.down_revision == "0003_cli_sessions"
    assert callable(mod.upgrade)
    assert callable(mod.downgrade)
