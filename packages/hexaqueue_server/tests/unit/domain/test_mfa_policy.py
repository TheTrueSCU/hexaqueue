"""Unit and Hypothesis property tests for MFA rollout policy and trusted devices."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from hexaqueue_server.domain.mfa_policy import (
    MfaPolicyConfig,
    MfaPolicyMode,
    TrustedDeviceRecord,
    has_recent_mfa,
    hash_trusted_device_token,
    requires_mfa_enrollment,
    trusted_device_ttl_days,
)


class TestMfaPolicy:
    def test_progressive_enrollment_modes(self) -> None:
        now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
        future = (now + timedelta(days=7)).isoformat()
        past = (now - timedelta(days=1)).isoformat()

        assert not requires_mfa_enrollment(
            MfaPolicyConfig(mode=MfaPolicyMode.OPTIONAL),
            is_admin=True,
            is_enrolled=False,
            now=now,
        )
        assert not requires_mfa_enrollment(
            MfaPolicyConfig(mode=MfaPolicyMode.NUDGE),
            is_admin=True,
            is_enrolled=False,
            now=now,
        )
        admin_req = MfaPolicyConfig(mode=MfaPolicyMode.REQUIRED_FOR_ADMIN)
        assert requires_mfa_enrollment(
            admin_req, is_admin=True, is_enrolled=False, now=now
        )
        assert not requires_mfa_enrollment(
            admin_req, is_admin=False, is_enrolled=False, now=now
        )
        assert not requires_mfa_enrollment(
            admin_req, is_admin=True, is_enrolled=True, now=now
        )

        grace = MfaPolicyConfig(mode=MfaPolicyMode.REQUIRED_ALL, grace_until=future)
        assert not requires_mfa_enrollment(
            grace, is_admin=False, is_enrolled=False, now=now
        )
        expired_grace = MfaPolicyConfig(
            mode=MfaPolicyMode.REQUIRED_ALL, grace_until=past
        )
        assert requires_mfa_enrollment(
            expired_grace, is_admin=False, is_enrolled=False, now=now
        )

    def test_has_recent_mfa_checks_amr_and_age(self) -> None:
        now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
        assert has_recent_mfa(
            {
                "amr": ["pwd", "otp"],
                "mfa_verified_at": (now - timedelta(minutes=5)).isoformat(),
            },
            max_age_seconds=900,
            now=now,
        )
        assert has_recent_mfa(
            {"amr": ["hwk"], "mfa_verified_at": now.timestamp() - 60},
            max_age_seconds=900,
            now=now,
        )
        # Password only is rejected
        assert not has_recent_mfa(
            {"amr": ["pwd"], "mfa_verified_at": now.isoformat()},
            max_age_seconds=900,
            now=now,
        )
        # Stale timestamp is rejected
        assert not has_recent_mfa(
            {
                "amr": ["otp"],
                "mfa_verified_at": (now - timedelta(minutes=20)).isoformat(),
            },
            max_age_seconds=900,
            now=now,
        )
        # Invalid timestamp degrades to False
        assert not has_recent_mfa(
            {"amr": ["otp"], "mfa_verified_at": "not-a-timestamp"},
            now=now,
        )

    def test_trusted_device_validity_and_role_ttl(self) -> None:
        cfg = MfaPolicyConfig()
        assert trusted_device_ttl_days(cfg, is_admin=False) == 30
        assert trusted_device_ttl_days(cfg, is_admin=True) == 0

        now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
        rec = TrustedDeviceRecord(
            device_id="d1",
            principal_id="alice",
            token_hash=hash_trusted_device_token("secret"),
            created_at=now.isoformat(),
            last_used_at=now.isoformat(),
            expires_at=(now + timedelta(days=1)).isoformat(),
        )
        assert rec.is_valid(now=now) is True
        assert rec.is_valid(now=now + timedelta(days=2)) is False
        revoked = rec.model_copy(update={"revoked_at": now.isoformat()})
        assert revoked.is_valid(now=now) is False

    @given(token=st.text(min_size=1, max_size=128))
    def test_hash_trusted_device_token_deterministic_hex(self, token: str) -> None:
        h1 = hash_trusted_device_token(token)
        h2 = hash_trusted_device_token(token)
        assert h1 == h2
        assert len(h1) == 64
        assert h1 != token
