"""Unit tests for cluster settings domain models, precedence, drift, and secret hygiene."""

from __future__ import annotations

import logging

import pytest

from hexaqueue_core.domain.exceptions import HexaqueueConfigError
from hexaqueue_core.domain.settings import (
    ENCRYPTED_PREFIX,
    MASKED_SECRET_VALUE,
    ClusterSettingRecord,
    SettingSource,
    SettingsPrecedenceMode,
    compute_config_hash,
    decrypt_secret_value,
    encrypt_secret_value,
    is_env_reference,
    mask_secret_value,
    protect_settings_dict,
    resolve_env_reference,
    resolve_namespace_settings,
    resolve_precedence_mode,
    unprotect_settings_dict,
)


def test_resolve_precedence_mode_defaults_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify HEXAQUEUE_SETTINGS_PRECEDENCE defaults to persisted_wins and rejects invalid."""
    monkeypatch.delenv("HEXAQUEUE_SETTINGS_PRECEDENCE", raising=False)
    default_mode = resolve_precedence_mode()
    assert default_mode == SettingsPrecedenceMode.PERSISTED_WINS

    monkeypatch.setenv("HEXAQUEUE_SETTINGS_PRECEDENCE", "env_wins")
    env_mode = resolve_precedence_mode()
    assert env_mode == SettingsPrecedenceMode.ENV_WINS

    with pytest.raises(HexaqueueConfigError):
        resolve_precedence_mode("invalid_mode")


def test_record_validation_rejects_empty_fields() -> None:
    """Verify ClusterSettingRecord enforces non-empty namespace and config_hash."""
    with pytest.raises(ValueError, match="namespace"):
        ClusterSettingRecord(namespace="  ", config_hash="abc")

    with pytest.raises(ValueError, match="config_hash"):
        ClusterSettingRecord(namespace="budget", config_hash="  ")


def test_env_reference_and_fernet_encryption_roundtrip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify env:VAR_NAME indirection and Fernet literal secret encryption/masking."""
    monkeypatch.setenv("HEXAQUEUE_TEST_WEBHOOK", "https://ntfy.sh/secret-topic")
    assert is_env_reference("env:HEXAQUEUE_TEST_WEBHOOK") is True
    assert is_env_reference("https://ntfy.sh/plain") is False
    resolved_ref = resolve_env_reference("env:HEXAQUEUE_TEST_WEBHOOK")
    assert resolved_ref == "https://ntfy.sh/secret-topic"

    # Literal secret without key raises HexaqueueConfigError
    monkeypatch.delenv("HEXAQUEUE_SETTINGS_ENCRYPTION_KEY", raising=False)
    with pytest.raises(HexaqueueConfigError):
        encrypt_secret_value("literal-secret-token")

    # env: reference is preserved without requiring an encryption key
    preserved = encrypt_secret_value("env:HEXAQUEUE_TEST_WEBHOOK")
    assert preserved == "env:HEXAQUEUE_TEST_WEBHOOK"

    # Literal secret with key encrypts and decrypts cleanly
    monkeypatch.setenv("HEXAQUEUE_SETTINGS_ENCRYPTION_KEY", "test-passphrase-123")
    ciphertext = encrypt_secret_value("literal-secret-token")
    assert ciphertext.startswith(ENCRYPTED_PREFIX)
    assert "literal-secret-token" not in ciphertext

    plaintext = decrypt_secret_value(ciphertext)
    assert plaintext == "literal-secret-token"

    # Wrong key fails cleanly
    with pytest.raises(HexaqueueConfigError):
        decrypt_secret_value(ciphertext, encryption_key="wrong-key")

    # Masking preserves env: refs and masks literal/encrypted secrets
    assert (
        mask_secret_value("env:HEXAQUEUE_TEST_WEBHOOK") == "env:HEXAQUEUE_TEST_WEBHOOK"
    )
    assert mask_secret_value(ciphertext) == MASKED_SECRET_VALUE
    assert mask_secret_value(["env:A", ciphertext]) == ["env:A", MASKED_SECRET_VALUE]


def test_protect_and_unprotect_settings_dict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify selective encryption and masking of sensitive keys in settings dicts."""
    monkeypatch.setenv("HEXAQUEUE_SETTINGS_ENCRYPTION_KEY", "unit-test-key")
    monkeypatch.setenv("MY_NTFY_URL", "https://ntfy.sh/ops")
    raw = {
        "enabled": True,
        "ntfy_url": "env:MY_NTFY_URL",
        "slack_webhook_url": "https://hooks.slack.com/services/T0/B0/XYZ",
    }
    protected = protect_settings_dict(raw)
    assert protected["enabled"] is True
    assert protected["ntfy_url"] == "env:MY_NTFY_URL"
    assert str(protected["slack_webhook_url"]).startswith(ENCRYPTED_PREFIX)

    decrypted = unprotect_settings_dict(protected, mask_secrets=False)
    assert decrypted["ntfy_url"] == "https://ntfy.sh/ops"
    assert (
        decrypted["slack_webhook_url"] == "https://hooks.slack.com/services/T0/B0/XYZ"
    )

    masked = unprotect_settings_dict(protected, mask_secrets=True)
    assert masked["ntfy_url"] == "env:MY_NTFY_URL"
    assert masked["slack_webhook_url"] == MASKED_SECRET_VALUE


def test_precedence_and_config_hash_drift_detection(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify persisted_wins vs env_wins and SHA-256 config drift warning."""
    initial_env = {"daily_cap_usd": 10.0, "strategy": "FIXED_DAILY_CAP"}
    initial_hash = compute_config_hash(initial_env)
    persisted = ClusterSettingRecord(
        namespace="budget",
        values={"daily_cap_usd": 25.0, "strategy": "LINEAR_CREDIT_PACING"},
        config_hash=initial_hash,
        updated_by="admin",
    )

    # Same env -> no drift, persisted wins
    no_drift = resolve_namespace_settings(
        "budget",
        initial_env,
        persisted,
        precedence=SettingsPrecedenceMode.PERSISTED_WINS,
    )
    assert no_drift.source == SettingSource.PERSISTED
    assert no_drift.config_drift is False
    assert no_drift.values["daily_cap_usd"] == 25.0

    # Changed env -> drift detected & warning logged, persisted still wins
    updated_env = {"daily_cap_usd": 1.0, "strategy": "FIXED_DAILY_CAP"}
    with caplog.at_level(logging.WARNING):
        drifted = resolve_namespace_settings(
            "budget",
            updated_env,
            persisted,
            precedence=SettingsPrecedenceMode.PERSISTED_WINS,
        )
    assert drifted.source == SettingSource.PERSISTED
    assert drifted.config_drift is True
    assert drifted.base_config_hash == initial_hash
    assert drifted.current_env_hash == compute_config_hash(updated_env)
    assert "Config drift detected" in caplog.text

    # env_wins -> env overrides persisted while still reporting drift metadata
    env_override = resolve_namespace_settings(
        "budget",
        updated_env,
        persisted,
        precedence=SettingsPrecedenceMode.ENV_WINS,
    )
    assert env_override.source == SettingSource.ENV
    assert env_override.config_drift is True
    assert env_override.values["daily_cap_usd"] == 1.0
