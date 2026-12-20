"""Domain models, precedence rules, and secret hygiene for cluster settings.

Notes/Architectural Intent:
    Provides pure domain primitives for durable runtime control-plane settings
    (such as ``budget``, ``intake``, and ``notifications``). Enforces explicit
    config-vs-persisted precedence (``persisted_wins`` vs ``env_wins``),
    SHA-256 config-hash drift detection between ``server.env`` and persisted
    overrides, ``env:VAR_NAME`` secret indirection, and Fernet at-rest
    encryption for literal sensitive values.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from enum import StrEnum
from typing import Self

from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict, Field, model_validator

from hexaqueue_core.domain.exceptions import HexaqueueConfigError

logger = logging.getLogger(__name__)

ENV_REF_PREFIX = "env:"
ENCRYPTED_PREFIX = "enc:v1:"
MASKED_SECRET_VALUE = "********"  # noqa: S105

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "secret",
    "token",
    "password",
    "api_key",
    "webhook",
    "ntfy_url",
    "apprise_url",
)

__all__ = [
    "ClusterSettingRecord",
    "compute_config_hash",
    "decrypt_secret_value",
    "encrypt_secret_value",
    "ENCRYPTED_PREFIX",
    "ENV_REF_PREFIX",
    "is_env_reference",
    "is_sensitive_key",
    "mask_secret_value",
    "MASKED_SECRET_VALUE",
    "protect_settings_dict",
    "resolve_env_reference",
    "resolve_namespace_settings",
    "resolve_precedence_mode",
    "ResolvedNamespaceSettings",
    "SettingNamespace",
    "SettingSource",
    "SettingsPrecedenceMode",
    "unprotect_settings_dict",
]


class SettingsPrecedenceMode(StrEnum):
    """Precedence policy when startup env config and persisted settings coexist.

    Notes/Architectural Intent:
        ``persisted_wins`` preserves runtime operator changes across restarts
        while surfacing drift warnings if ``server.env`` changed. ``env_wins``
        allows immutable IaC or emergency recovery boots to override persisted state.
    """

    PERSISTED_WINS = "persisted_wins"
    ENV_WINS = "env_wins"


class SettingSource(StrEnum):
    """Origin of the effective configuration values for a namespace."""

    ENV = "env"
    PERSISTED = "persisted"
    DEFAULT = "default"


class SettingNamespace(StrEnum):
    """Well-known typed control-plane setting namespaces."""

    BUDGET = "budget"
    COLLATERAL_GC = "collateral_gc"
    INTAKE = "intake"
    NOTIFICATIONS = "notifications"


class ClusterSettingRecord(BaseModel):
    """Persisted override record for a cluster settings namespace.

    Args:
        namespace: Logical settings namespace (e.g. ``budget``, ``intake``).
        values: Stored key-value payload (with literal secrets encrypted).
        source: Origin marker for the persisted record.
        config_hash: SHA-256 digest of startup env defaults when persisted.
        updated_at: UTC timestamp of the last write.
        updated_by: Actor identity that wrote the override.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(description="Settings namespace identifier")
    values: dict[str, object] = Field(
        default_factory=dict, description="Persisted namespace key-value payload"
    )
    source: SettingSource = Field(
        default=SettingSource.PERSISTED, description="Origin of this record"
    )
    config_hash: str = Field(
        description="SHA-256 digest of startup env defaults at write time"
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="UTC timestamp of last update",
    )
    updated_by: str = Field(
        default="system", description="Operator or service identity"
    )

    @model_validator(mode="after")
    def validate_invariants(self) -> Self:
        """Validate namespace and hash invariants."""
        if not self.namespace.strip():
            msg = "namespace cannot be empty"
            raise ValueError(msg)
        if not self.config_hash.strip():
            msg = "config_hash cannot be empty"
            raise ValueError(msg)
        return self


class ResolvedNamespaceSettings(BaseModel):
    """Effective resolved settings and drift metadata for a namespace.

    Args:
        namespace: Logical settings namespace.
        values: Effective key-value settings (resolved or masked).
        source: Effective source (``env`` or ``persisted``).
        precedence: Active ``SettingsPrecedenceMode``.
        config_drift: True if current startup env hash differs from persisted base hash.
        base_config_hash: Startup env hash recorded when persisted override was written.
        current_env_hash: Startup env hash computed for the current process.
        updated_at: UTC timestamp of persisted override if present.
        updated_by: Actor identity of persisted override if present.
        has_persisted_override: True if a persisted record exists in storage.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str
    values: dict[str, object] = Field(default_factory=dict)
    source: SettingSource
    precedence: SettingsPrecedenceMode
    config_drift: bool = False
    base_config_hash: str | None = None
    current_env_hash: str
    updated_at: datetime | None = None
    updated_by: str | None = None
    has_persisted_override: bool = False


def resolve_precedence_mode(raw: str | None = None) -> SettingsPrecedenceMode:
    """Resolve settings precedence mode from argument or environment.

    Args:
        raw: Optional explicit mode string; defaults to
            ``HEXAQUEUE_SETTINGS_PRECEDENCE`` or ``persisted_wins``.

    Returns:
        Validated ``SettingsPrecedenceMode``.

    Raises:
        HexaqueueConfigError: If the configured mode is unrecognized.
    """
    candidate = (
        raw
        if raw is not None
        else os.environ.get("HEXAQUEUE_SETTINGS_PRECEDENCE", "persisted_wins")
    )
    normalized = candidate.strip().lower()
    try:
        return SettingsPrecedenceMode(normalized)
    except ValueError as exc:
        msg = (
            f"Invalid HEXAQUEUE_SETTINGS_PRECEDENCE {candidate!r}; "
            "expected 'persisted_wins' or 'env_wins'."
        )
        raise HexaqueueConfigError(msg) from exc


def compute_config_hash(values: Mapping[str, object]) -> str:
    """Compute a deterministic SHA-256 hex digest for a settings mapping.

    Args:
        values: Configuration mapping to hash.

    Returns:
        Lowercase 64-character SHA-256 hex digest.
    """
    canonical = json.dumps(
        dict(values), sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def is_env_reference(value: object) -> bool:
    """Return True if value is an ``env:VAR_NAME`` indirection reference."""
    return (
        isinstance(value, str)
        and value.startswith(ENV_REF_PREFIX)
        and len(value) > len(ENV_REF_PREFIX)
        and bool(value[len(ENV_REF_PREFIX) :].strip())
    )


def resolve_env_reference(value: str) -> str | None:
    """Resolve an ``env:VAR_NAME`` reference against ``os.environ``."""
    if not is_env_reference(value):
        return value
    var_name = value[len(ENV_REF_PREFIX) :].strip()
    return os.environ.get(var_name)


def is_sensitive_key(
    key: str, explicit_secret_keys: Collection[str] | None = None
) -> bool:
    """Determine whether a setting key holds sensitive credential material."""
    if explicit_secret_keys and key in explicit_secret_keys:
        return True
    lowered = key.lower()
    return any(tok in lowered for tok in _SENSITIVE_KEY_TOKENS)


def _derive_fernet(encryption_key: str) -> Fernet:
    """Construct a Fernet cipher from a raw Fernet key or arbitrary passphrase."""
    raw_bytes = encryption_key.strip().encode("utf-8")
    try:
        return Fernet(raw_bytes)
    except (ValueError, TypeError):
        derived = base64.urlsafe_b64encode(hashlib.sha256(raw_bytes).digest())
        return Fernet(derived)


def encrypt_secret_value(plaintext: str, encryption_key: str | None = None) -> str:
    """Encrypt a literal secret value at rest using Fernet.

    Args:
        plaintext: Raw secret string, ``env:VAR_NAME`` reference, or already
            encrypted ``enc:v1:...`` token.
        encryption_key: Optional encryption key override; defaults to
            ``HEXAQUEUE_SETTINGS_ENCRYPTION_KEY``.

    Returns:
        ``env:VAR_NAME`` unchanged, or ``enc:v1:<token>`` ciphertext.

    Raises:
        HexaqueueConfigError: If a literal secret is provided without an
            encryption key configured.
    """
    if is_env_reference(plaintext) or plaintext.startswith(ENCRYPTED_PREFIX):
        return plaintext
    key = encryption_key or os.environ.get("HEXAQUEUE_SETTINGS_ENCRYPTION_KEY")
    if not key or not key.strip():
        msg = (
            "Literal secret values require HEXAQUEUE_SETTINGS_ENCRYPTION_KEY "
            "or an 'env:VAR_NAME' reference."
        )
        raise HexaqueueConfigError(msg)
    fernet = _derive_fernet(key)
    token = fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")
    return f"{ENCRYPTED_PREFIX}{token}"


def decrypt_secret_value(stored: str, encryption_key: str | None = None) -> str | None:
    """Decrypt a stored ``enc:v1:...`` secret or resolve an ``env:VAR_NAME`` ref.

    Args:
        stored: Stored setting value.
        encryption_key: Optional encryption key override; defaults to
            ``HEXAQUEUE_SETTINGS_ENCRYPTION_KEY``.

    Returns:
        Decrypted plaintext string, resolved env var value, or None if unset.

    Raises:
        HexaqueueConfigError: If decryption key is missing or token is invalid.
    """
    if is_env_reference(stored):
        return resolve_env_reference(stored)
    if not stored.startswith(ENCRYPTED_PREFIX):
        return stored
    key = encryption_key or os.environ.get("HEXAQUEUE_SETTINGS_ENCRYPTION_KEY")
    if not key or not key.strip():
        msg = "HEXAQUEUE_SETTINGS_ENCRYPTION_KEY is required to decrypt persisted secrets."
        raise HexaqueueConfigError(msg)
    fernet = _derive_fernet(key)
    ciphertext = stored[len(ENCRYPTED_PREFIX) :].encode("ascii")
    try:
        return fernet.decrypt(ciphertext).decode("utf-8")
    except InvalidToken as exc:
        msg = "Failed to decrypt persisted setting with configured encryption key."
        raise HexaqueueConfigError(msg) from exc


def mask_secret_value(stored: object) -> object:
    """Mask sensitive literal values for read projections while preserving ``env:`` refs."""
    if stored is None or stored == "":
        return stored
    if is_env_reference(stored):
        return stored
    if isinstance(stored, list):
        return [mask_secret_value(item) for item in stored]
    return MASKED_SECRET_VALUE


def _protect_value(value: object, encryption_key: str | None) -> object:
    """Encrypt string or list-of-strings secret values recursively."""
    if value is None or value == "":
        return value
    if isinstance(value, str):
        return encrypt_secret_value(value, encryption_key=encryption_key)
    if isinstance(value, list):
        return [_protect_value(item, encryption_key) for item in value]
    return value


def _unprotect_value(
    value: object, encryption_key: str | None, mask_secrets: bool
) -> object:
    """Decrypt or mask stored secret values recursively."""
    if value is None or value == "":
        return value
    if mask_secrets:
        return mask_secret_value(value)
    if isinstance(value, str):
        return decrypt_secret_value(value, encryption_key=encryption_key)
    if isinstance(value, list):
        return [_unprotect_value(item, encryption_key, mask_secrets) for item in value]
    return value


def protect_settings_dict(
    values: Mapping[str, object],
    secret_keys: Collection[str] | None = None,
    encryption_key: str | None = None,
) -> dict[str, object]:
    """Protect sensitive fields in a settings dict before persistence.

    Args:
        values: Raw settings dictionary.
        secret_keys: Optional explicit collection of sensitive key names.
        encryption_key: Optional encryption key override.

    Returns:
        Copy of ``values`` with sensitive literal fields encrypted at rest.
    """
    protected: dict[str, object] = {}
    for key, val in values.items():
        if is_sensitive_key(key, secret_keys):
            protected[key] = _protect_value(val, encryption_key)
        else:
            protected[key] = val
    return protected


def unprotect_settings_dict(
    values: Mapping[str, object],
    secret_keys: Collection[str] | None = None,
    encryption_key: str | None = None,
    mask_secrets: bool = False,
) -> dict[str, object]:
    """Resolve or mask sensitive fields from a persisted settings dict.

    Args:
        values: Persisted settings dictionary.
        secret_keys: Optional explicit collection of sensitive key names.
        encryption_key: Optional encryption key override.
        mask_secrets: If True, masks literal/encrypted secrets instead of decrypting.

    Returns:
        Copy of ``values`` with secrets decrypted/resolved or masked.
    """
    resolved: dict[str, object] = {}
    for key, val in values.items():
        if is_sensitive_key(key, secret_keys):
            resolved[key] = _unprotect_value(val, encryption_key, mask_secrets)
        else:
            resolved[key] = val
    return resolved


def resolve_namespace_settings(
    namespace: str,
    env_defaults: Mapping[str, object],
    persisted: ClusterSettingRecord | None,
    precedence: SettingsPrecedenceMode | None = None,
    secret_keys: Collection[str] | None = None,
    encryption_key: str | None = None,
    mask_secrets: bool = False,
) -> ResolvedNamespaceSettings:
    """Resolve effective settings for a namespace with precedence and drift detection.

    Args:
        namespace: Logical settings namespace.
        env_defaults: Startup configuration values derived from ``server.env`` / CLI.
        persisted: Optional persisted override record from storage.
        precedence: Optional explicit precedence mode; defaults to env config.
        secret_keys: Optional explicit collection of sensitive key names.
        encryption_key: Optional encryption key override.
        mask_secrets: When True, masks sensitive values for safe API/UI projection.

    Returns:
        ``ResolvedNamespaceSettings`` with effective values and drift metadata.
    """
    mode = precedence or resolve_precedence_mode()
    current_env_hash = compute_config_hash(env_defaults)
    resolved_env = unprotect_settings_dict(
        env_defaults,
        secret_keys=secret_keys,
        encryption_key=encryption_key,
        mask_secrets=mask_secrets,
    )

    if persisted is None:
        return ResolvedNamespaceSettings(
            namespace=namespace,
            values=resolved_env,
            source=SettingSource.ENV,
            precedence=mode,
            config_drift=False,
            base_config_hash=None,
            current_env_hash=current_env_hash,
            has_persisted_override=False,
        )

    drift = persisted.config_hash != current_env_hash
    safe_namespace = namespace.replace("\r", "").replace("\n", "")
    if mode == SettingsPrecedenceMode.ENV_WINS:
        if drift:
            logger.info(
                "Settings namespace '%s' has persisted override (base_hash=%s) "
                "overridden by env_wins (env_hash=%s).",
                safe_namespace,
                persisted.config_hash[:12],
                current_env_hash[:12],
            )
        return ResolvedNamespaceSettings(
            namespace=namespace,
            values=resolved_env,
            source=SettingSource.ENV,
            precedence=mode,
            config_drift=drift,
            base_config_hash=persisted.config_hash,
            current_env_hash=current_env_hash,
            updated_at=persisted.updated_at,
            updated_by=persisted.updated_by,
            has_persisted_override=True,
        )

    if drift:
        logger.warning(
            "Config drift detected for cluster settings namespace '%s': "
            "startup env hash %s differs from persisted base_config_hash %s. "
            "Persisted override remains active (persisted_wins); reset via "
            "DELETE /v1/cluster/settings/%s to adopt new env defaults.",
            safe_namespace,
            current_env_hash[:12],
            persisted.config_hash[:12],
            safe_namespace,
        )

    unprotected_persisted = unprotect_settings_dict(
        persisted.values,
        secret_keys=secret_keys,
        encryption_key=encryption_key,
        mask_secrets=mask_secrets,
    )
    merged = {**resolved_env, **unprotected_persisted}
    return ResolvedNamespaceSettings(
        namespace=namespace,
        values=merged,
        source=SettingSource.PERSISTED,
        precedence=mode,
        config_drift=drift,
        base_config_hash=persisted.config_hash,
        current_env_hash=current_env_hash,
        updated_at=persisted.updated_at,
        updated_by=persisted.updated_by,
        has_persisted_override=True,
    )
