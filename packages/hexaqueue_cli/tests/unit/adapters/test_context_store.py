"""Unit tests for TomlContextStoreAdapter and 0600 credential file permissions."""

import stat
from pathlib import Path

import pytest
from pydantic import SecretStr

from hexaqueue_cli.adapters.context_store import TomlContextStoreAdapter
from hexaqueue_cli.domain.contexts import ClusterContext


def test_toml_context_store_persists_with_0600_permissions(tmp_path: Path) -> None:
    """Verify contexts.toml round-trip persistence and 0600/0700 permissions."""
    target = tmp_path / "cfg" / "contexts.toml"
    store = TomlContextStoreAdapter(path=target)

    empty = store.load()
    assert empty.active_context is None
    assert empty.contexts == {}

    ctx = ClusterContext(
        name="oci-prod",
        controller_url="https://hq.example.ts.net",
        user_id="rjdw",
        token=SecretStr("secret-tok-123"),
        dashboard_url="https://dash.example.ts.net",
    )
    store.set_context(ctx, activate=True)

    assert target.exists()
    file_mode = stat.S_IMODE(target.stat().st_mode)
    dir_mode = stat.S_IMODE(target.parent.stat().st_mode)
    assert file_mode == 0o600
    assert dir_mode == 0o700

    reloaded = store.load()
    assert reloaded.active_context == "oci-prod"
    loaded_ctx = reloaded.get_active()
    assert loaded_ctx is not None
    assert loaded_ctx.controller_url == "https://hq.example.ts.net"
    assert loaded_ctx.user_id == "rjdw"
    assert loaded_ctx.token is not None
    assert loaded_ctx.token.get_secret_value() == "secret-tok-123"

    store.set_active_context(None)
    assert store.load().active_context is None

    with pytest.raises(KeyError):
        store.set_active_context("missing")

    removed = store.remove_context("oci-prod")
    assert removed is True
    assert store.remove_context("oci-prod") is False
