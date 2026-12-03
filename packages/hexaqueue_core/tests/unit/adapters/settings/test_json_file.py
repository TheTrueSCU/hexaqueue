"""Unit tests for JsonFileClusterSettingsAdapter (0600 JSON file persistence)."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from hexaqueue_core.adapters.settings.json_file import (
    JsonFileClusterSettingsAdapter,
    default_settings_file_path,
)
from hexaqueue_core.domain.settings import ENCRYPTED_PREFIX


def test_default_settings_file_path() -> None:
    """Verify default settings path targets ~/.config/hexaqueue/settings.json."""
    path = default_settings_file_path()
    assert path.name == "settings.json"
    assert path.parent.name == "hexaqueue"


@pytest.mark.asyncio
async def test_json_file_adapter_persists_with_0600_permissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify JsonFileClusterSettingsAdapter writes 0600 JSON and survives re-instantiation."""
    monkeypatch.setenv("HEXAQUEUE_SETTINGS_ENCRYPTION_KEY", "file-adapter-key")
    settings_path = tmp_path / "nested" / "settings.json"
    adapter = JsonFileClusterSettingsAdapter(file_path=settings_path)

    env_defaults = {"ntfy_url": "env:HEXAQUEUE_NTFY_OPS_URL"}
    await adapter.save_namespace(
        "notifications",
        {"ntfy_url": "https://ntfy.sh/literal-secret", "enabled": True},
        env_defaults=env_defaults,
        updated_by="test-user",
    )

    assert settings_path.exists()
    mode = stat.S_IMODE(settings_path.stat().st_mode)
    assert mode == 0o600
    raw_disk = settings_path.read_text(encoding="utf-8")
    assert "literal-secret" not in raw_disk
    assert ENCRYPTED_PREFIX in raw_disk

    # Re-instantiate from same file to simulate process restart
    restarted = JsonFileClusterSettingsAdapter(file_path=settings_path)
    resolved = await restarted.resolve_namespace("notifications", env_defaults)
    assert resolved.values["ntfy_url"] == "https://ntfy.sh/literal-secret"
    assert resolved.values["enabled"] is True

    listed = await restarted.list_records()
    assert len(listed) == 1
    assert listed[0].namespace == "notifications"

    removed = await restarted.reset_namespace("notifications")
    assert removed is True
    assert await restarted.list_records() == []
