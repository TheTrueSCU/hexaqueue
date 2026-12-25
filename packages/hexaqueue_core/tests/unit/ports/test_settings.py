"""Unit tests for ClusterSettingsPort contract and base helper methods."""

from __future__ import annotations

import pytest
from hexastack_core.ports.composite import is_single_adapter_only

from hexaqueue_core.adapters.settings.in_memory import InMemoryClusterSettingsAdapter
from hexaqueue_core.domain.settings import (
    MASKED_SECRET_VALUE,
    SettingSource,
    SettingsPrecedenceMode,
)
from hexaqueue_core.ports.settings import ClusterSettingsPort


@pytest.mark.asyncio
async def test_cluster_settings_port_save_resolve_and_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify save_namespace, resolve_namespace, and reset_namespace lifecycle."""
    monkeypatch.setenv("HEXAQUEUE_SETTINGS_ENCRYPTION_KEY", "port-test-key")
    port = InMemoryClusterSettingsAdapter()
    env_defaults = {"accepting_jobs": True, "webhook_url": "env:OPS_WEBHOOK"}

    # Initially resolves from env
    initial = await port.resolve_namespace("intake", env_defaults)
    assert initial.source == SettingSource.ENV
    assert initial.has_persisted_override is False
    assert initial.values["accepting_jobs"] is True

    # Save override with literal secret
    saved = await port.save_namespace(
        "intake",
        {"accepting_jobs": False, "webhook_url": "https://example.com/hook"},
        env_defaults=env_defaults,
        updated_by="operator-1",
    )
    assert saved.namespace == "intake"
    assert saved.updated_by == "operator-1"

    # Masked projection hides literal secret
    masked = await port.resolve_namespace("intake", env_defaults, mask_secrets=True)
    assert masked.source == SettingSource.PERSISTED
    assert masked.has_persisted_override is True
    assert masked.values["accepting_jobs"] is False
    assert masked.values["webhook_url"] == MASKED_SECRET_VALUE

    # Unmasked projection decrypts literal secret
    unmasked = await port.resolve_namespace("intake", env_defaults, mask_secrets=False)
    assert unmasked.values["webhook_url"] == "https://example.com/hook"

    # env_wins overrides persisted
    env_won = await port.resolve_namespace(
        "intake", env_defaults, precedence=SettingsPrecedenceMode.ENV_WINS
    )
    assert env_won.source == SettingSource.ENV
    assert env_won.values["accepting_jobs"] is True

    # Reset clears persisted override
    was_reset = await port.reset_namespace("intake")
    assert was_reset is True
    again = await port.reset_namespace("intake")
    assert again is False
    after_reset = await port.resolve_namespace("intake", env_defaults)
    assert after_reset.has_persisted_override is False
    assert after_reset.source == SettingSource.ENV


def test_cluster_settings_port_is_single_adapter_only() -> None:
    """Verify ClusterSettingsPort forbids compositing."""
    assert is_single_adapter_only(ClusterSettingsPort) is True
