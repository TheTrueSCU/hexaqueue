"""Unit tests for OpenFeature capability flags adapter."""

from __future__ import annotations

import pytest

from hexaqueue_core.domain.rbac import AuthzContext
from hexaqueue_dashboard.adapters.feature_flags import (
    DEFAULT_FLAG_VALUES,
    HexaqueueFeatureFlags,
)


def test_feature_flags_defaults_and_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify OpenFeature defaults, explicit overrides, and env overrides."""
    flags = HexaqueueFeatureFlags(overrides={"ui.experimental_executors": True})
    ctx = AuthzContext.from_roles("alice", ["operator"])
    assert flags.is_enabled("ui.experimental_executors", ctx) is True
    assert flags.is_enabled("ui.csp_native_toggle", ctx) is True

    monkeypatch.setenv("HEXAQUEUE_FLAG_UI_XTERM_TERMINAL", "false")
    plain_flags = HexaqueueFeatureFlags()
    assert plain_flags.is_enabled("ui.xterm_terminal", ctx) is False
    assert "ui.role_switcher" in DEFAULT_FLAG_VALUES
