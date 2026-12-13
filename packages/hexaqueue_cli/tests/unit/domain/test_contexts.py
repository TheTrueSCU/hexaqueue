"""Unit tests for ClusterContext, ContextsConfig, and path resolution."""

from pathlib import Path

import pytest
from pydantic import SecretStr

from hexaqueue_cli.domain.contexts import (
    ClusterContext,
    ContextsConfig,
    resolve_contexts_path,
)


def test_cluster_context_normalization_and_active_lookup() -> None:
    """Verify URL normalization, SecretStr masking, and active context lookup."""
    ctx = ClusterContext(
        name="  oci-prod  ",
        controller_url="https://hq.tailnet.ts.net/ ",
        user_id=" rjdw ",
        token=SecretStr("tok-secret"),
    )
    assert ctx.name == "oci-prod"
    assert ctx.controller_url == "https://hq.tailnet.ts.net"
    assert ctx.user_id == "rjdw"
    assert "tok-secret" not in repr(ctx)

    cfg = ContextsConfig(active_context="oci-prod", contexts={"oci-prod": ctx})
    active = cfg.get_active()
    assert active is not None
    assert active.name == "oci-prod"

    empty_cfg = ContextsConfig()
    assert empty_cfg.get_active() is None


def test_resolve_contexts_path_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify HEXAQUEUE_CONTEXTS_FILE > XDG_CONFIG_HOME > ~/.config/hexaqueue/contexts.toml."""
    custom_file = tmp_path / "custom.toml"
    monkeypatch.setenv("HEXAQUEUE_CONTEXTS_FILE", str(custom_file))
    assert resolve_contexts_path() == custom_file

    monkeypatch.delenv("HEXAQUEUE_CONTEXTS_FILE", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert resolve_contexts_path() == tmp_path / "xdg" / "hexaqueue" / "contexts.toml"
