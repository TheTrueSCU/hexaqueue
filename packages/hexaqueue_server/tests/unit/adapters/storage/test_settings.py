"""Unit tests for DatabaseClusterSettingsAdapter (SQLite / Oracle ADB)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.settings import (
    ENCRYPTED_PREFIX,
    MASKED_SECRET_VALUE,
    SettingSource,
)
from hexaqueue_server.adapters.storage.settings import DatabaseClusterSettingsAdapter


def test_database_settings_from_env_requires_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify from_env raises HexaqueueError when no DB env vars are set."""
    monkeypatch.delenv("HEXAQUEUE_ORACLE_ADB_DSN", raising=False)
    monkeypatch.delenv("HEXAQUEUE_ORACLE_ADB_PASSWORD", raising=False)
    monkeypatch.delenv("HEXAQUEUE_DATABASE_URL", raising=False)
    with pytest.raises(HexaqueueError):
        DatabaseClusterSettingsAdapter.from_env()


@pytest.mark.asyncio
async def test_database_settings_sqlite_restart_roundtrip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify DatabaseClusterSettingsAdapter persists, updates, masks, and resets."""
    db_file = tmp_path / "cluster_settings.db"
    db_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("HEXAQUEUE_DATABASE_URL", db_url)
    monkeypatch.setenv("HEXAQUEUE_SETTINGS_ENCRYPTION_KEY", "db-test-secret-key")

    adapter1 = DatabaseClusterSettingsAdapter.from_env()
    env_defaults = {
        "strategy": "FIXED_DAILY_CAP",
        "daily_cap_usd": 1.0,
        "slack_webhook_url": "env:SLACK_URL",
    }

    await adapter1.save_namespace(
        "budget",
        {
            "strategy": "LINEAR_CREDIT_PACING",
            "daily_cap_usd": 15.0,
            "slack_webhook_url": "https://hooks.slack.com/services/123",
        },
        env_defaults=env_defaults,
        updated_by="ops-admin",
    )

    # Update existing record
    await adapter1.save_namespace(
        "budget",
        {
            "strategy": "LINEAR_CREDIT_PACING",
            "daily_cap_usd": 20.0,
            "slack_webhook_url": "https://hooks.slack.com/services/456",
        },
        env_defaults=env_defaults,
        updated_by="ops-admin-2",
    )

    # Simulate process restart with new adapter instance
    adapter2 = DatabaseClusterSettingsAdapter.from_env()
    raw_record = await adapter2.get_record("budget")
    assert raw_record is not None
    assert str(raw_record.values["slack_webhook_url"]).startswith(ENCRYPTED_PREFIX)

    masked = await adapter2.resolve_namespace("budget", env_defaults, mask_secrets=True)
    assert masked.source == SettingSource.PERSISTED
    assert masked.values["daily_cap_usd"] == 20.0
    assert masked.values["slack_webhook_url"] == MASKED_SECRET_VALUE
    assert masked.updated_by == "ops-admin-2"

    unmasked = await adapter2.resolve_namespace(
        "budget", env_defaults, mask_secrets=False
    )
    assert (
        unmasked.values["slack_webhook_url"] == "https://hooks.slack.com/services/456"
    )

    listed = await adapter2.list_records()
    assert [r.namespace for r in listed] == ["budget"]

    removed = await adapter2.reset_namespace("budget")
    assert removed is True
    removed_again = await adapter2.reset_namespace("budget")
    assert removed_again is False


def test_database_settings_from_env_oracle_adb_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify from_env constructs an Oracle ADB engine when ADB env vars are set."""
    monkeypatch.setenv("HEXAQUEUE_ORACLE_ADB_DSN", "mydb_high")
    monkeypatch.setenv("HEXAQUEUE_ORACLE_ADB_PASSWORD", "pw123")
    monkeypatch.setenv("HEXAQUEUE_ORACLE_ADB_WALLET_DIR", "/tmp/wallet")
    monkeypatch.setenv("HEXAQUEUE_ORACLE_ADB_WALLET_PASSWORD", "wpw")

    fake_oracledb = MagicMock()
    fake_engine = MagicMock()
    with (
        patch("hexaqueue_server.adapters.storage.settings.oracledb", fake_oracledb),
        patch(
            "hexaqueue_server.adapters.storage.settings.create_engine",
            return_value=fake_engine,
        ) as mock_create,
    ):
        adapter = DatabaseClusterSettingsAdapter.from_env(auto_create_schema=False)
        assert adapter._engine is fake_engine
        creator_fn = mock_create.call_args.kwargs["creator"]
        creator_fn()
        fake_oracledb.connect.assert_called_once()
