"""MFA rollout policy, step-up verification, and trusted-device domain models.

Notes/Architectural Intent:
    Supports staged MFA adoption (optional -> nudge -> required for admins ->
    required for all) rather than a big-bang cutoff at time 0. Separates
    routine login MFA (which a trusted device may skip for a bounded window)
    from sensitive admin step-up actions (which always require a fresh
    ``mfa_verified_at`` timestamp and ``amr`` second-factor claim).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

MFA_AMR_VALUES: frozenset[str] = frozenset({"otp", "hwk", "mfa", "swk"})
TRUSTED_DEVICE_COOKIE_NAME = "hxq_trusted_device"


class MfaPolicyMode(StrEnum):
    """Progressive MFA enforcement modes for interactive human sessions."""

    NUDGE = "nudge"
    OPTIONAL = "optional"
    REQUIRED_ALL = "required_all"
    REQUIRED_FOR_ADMIN = "required_for_admin"


class MfaPolicyConfig(BaseModel):
    """Configuration governing MFA rollout, step-up TTL, and trusted devices."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    grace_until: str | None = Field(
        default=None,
        description="Optional ISO-8601 UTC deadline before redirecting unenrolled users to setup",
    )
    mode: MfaPolicyMode = Field(
        default=MfaPolicyMode.NUDGE,
        description="Current progressive rollout mode (defaults to opt-in + nudge)",
    )
    step_up_max_age_seconds: int = Field(
        default=900,
        ge=60,
        le=3600,
        description="Maximum age of mfa_verified_at for sensitive admin step-up actions",
    )
    trusted_device_days_admin: int = Field(
        default=0,
        ge=0,
        le=14,
        description="Hard TTL in days for admin trusted devices (0 disables remembering)",
    )
    trusted_device_days_user: int = Field(
        default=30,
        ge=0,
        le=90,
        description="Hard TTL in days for standard user trusted devices",
    )


class TrustedDeviceRecord(BaseModel):
    """Server-side persisted trusted browser record (token hash only).

    Notes/Architectural Intent:
        Stores only the SHA-256 hash of the opaque CSPRNG cookie value so a
        database read never leaks usable device-bypass credentials.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    created_at: str = Field(description="ISO-8601 UTC creation timestamp")
    device_id: str = Field(description="Opaque record identifier")
    expires_at: str = Field(description="ISO-8601 UTC hard expiration timestamp")
    label: str = Field(default="Browser", description="User-facing browser/OS label")
    last_used_at: str = Field(description="ISO-8601 UTC last-seen timestamp")
    principal_id: str = Field(description="Owning principal identifier")
    revoked_at: str | None = Field(
        default=None, description="ISO-8601 UTC revocation timestamp if revoked"
    )
    token_hash: str = Field(description="SHA-256 hex digest of the opaque cookie token")

    def is_valid(self, *, now: datetime | None = None) -> bool:
        """Return True if this trusted device is neither revoked nor expired.

        Args:
            now: Optional explicit UTC timestamp for deterministic testing.

        Returns:
            True when ``revoked_at`` is ``None`` and ``now < expires_at``.
        """
        if self.revoked_at is not None:
            return False
        current = now if now is not None else datetime.now(UTC)
        expires = datetime.fromisoformat(self.expires_at)
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        return current < expires


def hash_trusted_device_token(raw_token: str) -> str:
    """Return the SHA-256 hex digest of an opaque trusted-device token.

    Args:
        raw_token: Plaintext CSPRNG cookie value.

    Returns:
        Lowercase 64-character SHA-256 hex digest.
    """
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def trusted_device_ttl_days(config: MfaPolicyConfig, *, is_admin: bool) -> int:
    """Return the configured hard TTL in days for a trusted-device cookie.

    Args:
        config: Active ``MfaPolicyConfig``.
        is_admin: Whether the principal holds administrative privileges.

    Returns:
        Hard TTL in days (``0`` means trusted devices are disabled).
    """
    return (
        config.trusted_device_days_admin
        if is_admin
        else config.trusted_device_days_user
    )


def has_recent_mfa(
    claims: Mapping[str, object],
    *,
    max_age_seconds: int = 900,
    now: datetime | None = None,
) -> bool:
    """Check whether JWT claims satisfy fresh MFA step-up verification.

    Args:
        claims: Decoded JWT claims mapping.
        max_age_seconds: Maximum allowed age of ``mfa_verified_at`` in seconds.
        now: Optional explicit UTC timestamp for deterministic testing.

    Returns:
        True when ``amr`` contains a recognized MFA/hardware factor and
        ``mfa_verified_at`` is within ``max_age_seconds`` of ``now``.
    """
    raw_amr = claims.get("amr")
    if not isinstance(raw_amr, (list, tuple, set, frozenset)):
        return False
    amr_set = {str(item).strip().lower() for item in raw_amr}
    if not (amr_set & MFA_AMR_VALUES):
        return False

    raw_ts = claims.get("mfa_verified_at")
    if raw_ts is None:
        return False
    try:
        if isinstance(raw_ts, (int, float)):
            verified_at = datetime.fromtimestamp(float(raw_ts), tz=UTC)
        elif isinstance(raw_ts, str):
            verified_at = datetime.fromisoformat(raw_ts)
            if verified_at.tzinfo is None:
                verified_at = verified_at.replace(tzinfo=UTC)
        else:
            return False
    except (ValueError, OverflowError, OSError):
        return False

    current = now if now is not None else datetime.now(UTC)
    age = (current - verified_at).total_seconds()
    return 0.0 <= age <= float(max_age_seconds)


def requires_mfa_enrollment(
    config: MfaPolicyConfig,
    *,
    is_admin: bool,
    is_enrolled: bool,
    now: datetime | None = None,
) -> bool:
    """Determine whether an interactive user must be redirected to MFA setup.

    Args:
        config: Active ``MfaPolicyConfig``.
        is_admin: Whether the principal holds administrative privileges.
        is_enrolled: Whether the principal has at least one passkey or TOTP factor.
        now: Optional explicit UTC timestamp for deterministic testing.

    Returns:
        True only when policy mandates enrollment, the user is unenrolled,
        and any configured ``grace_until`` deadline has elapsed.
    """
    if is_enrolled:
        return False
    if config.mode in (MfaPolicyMode.OPTIONAL, MfaPolicyMode.NUDGE):
        return False
    if config.mode == MfaPolicyMode.REQUIRED_FOR_ADMIN and not is_admin:
        return False
    if config.grace_until is None:
        return True
    current = now if now is not None else datetime.now(UTC)
    deadline = datetime.fromisoformat(config.grace_until)
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return current >= deadline


__all__ = [
    "has_recent_mfa",
    "hash_trusted_device_token",
    "MFA_AMR_VALUES",
    "MfaPolicyConfig",
    "MfaPolicyMode",
    "requires_mfa_enrollment",
    "TRUSTED_DEVICE_COOKIE_NAME",
    "trusted_device_ttl_days",
    "TrustedDeviceRecord",
]
