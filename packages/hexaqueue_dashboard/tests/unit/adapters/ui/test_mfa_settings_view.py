"""Unit tests for hexaqueue_dashboard.adapters.ui.mfa_settings_view (#353)."""

from __future__ import annotations

from typing import Any

from hexaqueue_dashboard.adapters.ui.mfa_settings_view import (
    MfaFactorSummary,
    TrustedDeviceSummary,
    format_mfa_banner_text,
    render_admin_mfa_policy_card,
    render_mfa_self_service_card,
)


class _RecordingUI:
    def __init__(self, el_cls: type[Any]) -> None:
        self._el_cls = el_cls
        self.labels: list[str] = []
        self.buttons: list[tuple[str, Any]] = []

    def card(self) -> Any:
        return self._el_cls()

    def row(self) -> Any:
        return self._el_cls()

    def label(self, text: str) -> Any:
        self.labels.append(text)
        return self._el_cls(text)

    def select(self, _options: list[str], value: str = "", label: str = "") -> Any:
        return self._el_cls(value, label=label)

    def input(self, label: str = "", value: str = "") -> Any:
        return self._el_cls(value, label=label)

    def number(self, label: str = "", value: int = 0) -> Any:
        return self._el_cls(str(value), label=label)

    def button(self, text: str, on_click: Any = None) -> Any:
        self.buttons.append((text, on_click))
        return self._el_cls(text)


def test_format_mfa_banner_text_modes() -> None:
    assert (
        format_mfa_banner_text(mode="optional", is_enrolled=False, is_admin=True)
        is None
    )
    assert (
        format_mfa_banner_text(mode="required_all", is_enrolled=True, is_admin=True)
        is None
    )

    nudge = format_mfa_banner_text(mode="nudge", is_enrolled=False, is_admin=False)
    assert nudge is not None and "Passkey" in nudge

    non_admin = format_mfa_banner_text(
        mode="required_for_admin", is_enrolled=False, is_admin=False
    )
    assert non_admin is not None and "Protect" in non_admin

    admin_deadline = format_mfa_banner_text(
        mode="required_for_admin",
        is_enrolled=False,
        is_admin=True,
        grace_until="2027-01-10T00:00:00+00:00",
    )
    assert admin_deadline is not None and "2027-01-10" in admin_deadline

    admin_now = format_mfa_banner_text(
        mode="required_for_admin", is_enrolled=False, is_admin=True
    )
    assert admin_now is not None and "required" in admin_now


def test_self_service_card_callbacks_and_revoked_filtering(fake_el: type[Any]) -> None:
    revoked_factors: list[str] = []
    revoked_devices: list[str] = []
    revoked_all = False

    def _revoke_all() -> None:
        nonlocal revoked_all
        revoked_all = True

    ui = _RecordingUI(fake_el)
    render_mfa_self_service_card(
        ui,
        factors=[
            MfaFactorSummary(credential_id="cred-1", label="MacBook Touch ID"),
            MfaFactorSummary(
                credential_id="cred-2", label="YubiKey 5", discoverable=False
            ),
        ],
        totp_enabled=True,
        trusted_devices=[
            TrustedDeviceSummary(
                device_id="dev-1", label="Chrome", expires_at="2027-01-25"
            ),
            TrustedDeviceSummary(
                device_id="dev-old",
                label="Old Firefox",
                expires_at="2027-01-01",
                revoked_at="2026-12-20",
            ),
        ],
        on_revoke_factor=revoked_factors.append,
        on_revoke_device=revoked_devices.append,
        on_revoke_all_devices=_revoke_all,
    )
    assert "TOTP Authenticator: Enabled" in ui.labels
    assert "Trusted Devices (1)" in ui.labels
    assert all("Old Firefox" not in lbl for lbl in ui.labels)

    for _text, handler in ui.buttons:
        if handler is not None:
            handler()
    assert revoked_factors == ["cred-1", "cred-2"]
    assert revoked_devices == ["dev-1"]
    assert revoked_all is True


def test_admin_policy_card_hidden_for_non_admin_and_submits(fake_el: type[Any]) -> None:
    ui_user = _RecordingUI(fake_el)
    render_admin_mfa_policy_card(ui_user, is_admin=False, policy={"mode": "nudge"})
    assert ui_user.labels == []

    saved: list[dict[str, object]] = []
    ui_admin = _RecordingUI(fake_el)
    render_admin_mfa_policy_card(
        ui_admin,
        is_admin=True,
        policy={
            "mode": "required_for_admin",
            "grace_until": "",
            "step_up_max_age_seconds": 600,
            "trusted_device_days_user": 14,
            "trusted_device_days_admin": 0,
        },
        on_save=saved.append,
    )
    assert "Admin MFA Policy" in ui_admin.labels
    save_btn = next(
        handler for text, handler in ui_admin.buttons if text == "Save MFA Policy"
    )
    save_btn()
    assert saved == [
        {
            "mode": "required_for_admin",
            "grace_until": None,
            "step_up_max_age_seconds": 600,
            "trusted_device_days_user": 14,
            "trusted_device_days_admin": 0,
        }
    ]
