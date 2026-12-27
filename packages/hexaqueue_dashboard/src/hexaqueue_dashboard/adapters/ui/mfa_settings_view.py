"""Dashboard Security & MFA self-service and Admin policy settings views (#353).

Notes/Architectural Intent:
    Provides two focused NiceGUI cards reusing the server's ``/auth/mfa/*``,
    ``/auth/passkeys/*``, and ``/auth/trusted-devices/*`` contracts:
    - ``render_mfa_self_service_card``: Operator Profile self-service for
      Passkeys/YubiKeys, TOTP status, and trusted browser device revocation.
    - ``render_admin_mfa_policy_card``: Admin editor for progressive rollout
      mode (``optional`` -> ``nudge`` -> ``required_for_admin`` -> ``required_all``),
      grace deadline, step-up TTL, and role-aware trusted-device TTLs.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

MFA_POLICY_MODE_OPTIONS: tuple[str, ...] = (
    "optional",
    "nudge",
    "required_for_admin",
    "required_all",
)


@dataclass(frozen=True)
class MfaFactorSummary:
    """View model describing an enrolled passkey or hardware security key."""

    credential_id: str
    label: str
    discoverable: bool = True


@dataclass(frozen=True)
class TrustedDeviceSummary:
    """View model describing a non-sensitive trusted browser device entry."""

    device_id: str
    label: str
    expires_at: str
    revoked_at: str | None = None


def format_mfa_banner_text(
    *,
    mode: str,
    is_enrolled: bool,
    is_admin: bool,
    grace_until: str | None = None,
) -> str | None:
    """Return a rollout banner message for unenrolled interactive users.

    Args:
        mode: Active policy mode string (``optional``, ``nudge``, etc.).
        is_enrolled: Whether the user already has a passkey or TOTP factor.
        is_admin: Whether the user holds administrative privileges.
        grace_until: Optional ISO-8601 UTC enforcement deadline.

    Returns:
        Banner copy string when a prompt should be displayed, or ``None``.
    """
    if is_enrolled or mode == "optional":
        return None
    if mode == "nudge":
        return "Protect your account by enrolling a Passkey, YubiKey, or TOTP app."
    if mode == "required_for_admin" and not is_admin:
        return "Protect your account by enrolling a Passkey, YubiKey, or TOTP app."
    if grace_until:
        return f"MFA enrollment is required by {grace_until}. Set up a Passkey or TOTP app."
    return "MFA enrollment is required for your role. Set up a Passkey or TOTP app."


def render_mfa_self_service_card(
    ui: Any,
    *,
    factors: Sequence[MfaFactorSummary],
    totp_enabled: bool,
    trusted_devices: Sequence[TrustedDeviceSummary],
    on_revoke_factor: Callable[[str], None] | None = None,
    on_revoke_device: Callable[[str], None] | None = None,
    on_revoke_all_devices: Callable[[], None] | None = None,
) -> None:
    """Render the Operator Profile self-service Security & MFA card.

    Args:
        ui: NiceGUI ``ui`` module (injected for hermetic unit testing).
        factors: Enrolled passkey / hardware security key summaries.
        totp_enabled: Whether RFC 6238 TOTP 2FA is active.
        trusted_devices: Trusted browser device records (no token hashes).
        on_revoke_factor: Optional callback receiving ``credential_id``.
        on_revoke_device: Optional callback receiving ``device_id``.
        on_revoke_all_devices: Optional callback revoking all trusted devices.
    """
    with ui.card().classes("w-full gap-2"):
        ui.label("Security & MFA").classes("text-subtitle1 font-bold")
        totp_status = "Enabled" if totp_enabled else "Not configured"
        ui.label(f"TOTP Authenticator: {totp_status}").classes("text-body2")

        ui.label(f"Passkeys & Security Keys ({len(factors)})").classes(
            "text-caption font-medium"
        )
        if not factors:
            ui.label("No passkeys or security keys registered.").classes("text-caption")
        for factor in factors:
            kind = "Passkey" if factor.discoverable else "Security Key"
            with ui.row().classes("items-center justify-between w-full"):
                ui.label(f"{factor.label} ({kind})").classes("text-caption")
                if on_revoke_factor is not None:
                    cid = factor.credential_id
                    ui.button("Revoke", on_click=lambda _c=cid: on_revoke_factor(_c))

        active_devices = [d for d in trusted_devices if d.revoked_at is None]
        ui.label(f"Trusted Devices ({len(active_devices)})").classes(
            "text-caption font-medium"
        )
        if not active_devices:
            ui.label("No remembered browsers.").classes("text-caption")
        for device in active_devices:
            with ui.row().classes("items-center justify-between w-full"):
                ui.label(f"{device.label} (expires {device.expires_at})").classes(
                    "text-caption"
                )
                if on_revoke_device is not None:
                    did = device.device_id
                    ui.button("Forget", on_click=lambda _d=did: on_revoke_device(_d))
        if active_devices and on_revoke_all_devices is not None:
            ui.button("Revoke All Trusted Devices", on_click=on_revoke_all_devices)


def _as_int(value: object, default: int) -> int:
    """Safely convert a policy dict value to ``int``."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def render_admin_mfa_policy_card(
    ui: Any,
    *,
    is_admin: bool,
    policy: dict[str, object],
    on_save: Callable[[dict[str, object]], None] | None = None,
) -> None:
    """Render the Admin-only progressive MFA rollout policy configuration card.

    Args:
        ui: NiceGUI ``ui`` module (injected for hermetic unit testing).
        is_admin: Whether the active viewer holds admin privileges.
        policy: Current policy dict matching ``GET /auth/mfa/policy``.
        on_save: Optional callback invoked with the updated policy payload.
    """
    if not is_admin:
        return
    with ui.card().classes("w-full gap-2"):
        ui.label("Admin MFA Policy").classes("text-subtitle1 font-bold")
        mode_input = ui.select(
            list(MFA_POLICY_MODE_OPTIONS),
            value=str(policy.get("mode", "nudge")),
            label="Enforcement Mode",
        )
        grace_input = ui.input(
            label="Grace Deadline (ISO-8601 UTC)",
            value=str(policy.get("grace_until") or ""),
        )
        step_up_input = ui.number(
            label="Step-Up Max Age (seconds)",
            value=_as_int(policy.get("step_up_max_age_seconds"), 900),
        )
        user_ttl_input = ui.number(
            label="User Trusted Device TTL (days)",
            value=_as_int(policy.get("trusted_device_days_user"), 30),
        )
        admin_ttl_input = ui.number(
            label="Admin Trusted Device TTL (days, 0 disables)",
            value=_as_int(policy.get("trusted_device_days_admin"), 0),
        )
        if on_save is not None:

            def _submit() -> None:
                grace_raw = str(grace_input.value or "").strip()
                on_save(
                    {
                        "mode": str(mode_input.value or "nudge"),
                        "grace_until": grace_raw or None,
                        "step_up_max_age_seconds": int(step_up_input.value or 900),
                        "trusted_device_days_user": int(user_ttl_input.value or 30),
                        "trusted_device_days_admin": int(admin_ttl_input.value or 0),
                    }
                )

            ui.button("Save MFA Policy", on_click=_submit)


__all__ = [
    "format_mfa_banner_text",
    "MFA_POLICY_MODE_OPTIONS",
    "MfaFactorSummary",
    "render_admin_mfa_policy_card",
    "render_mfa_self_service_card",
    "TrustedDeviceSummary",
]
