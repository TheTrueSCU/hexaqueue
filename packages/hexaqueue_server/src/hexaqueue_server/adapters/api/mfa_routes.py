"""MFA step-up guard, trusted-device endpoints, and ``hexastack-auth`` MFA router (#353).

Notes/Architectural Intent:
    Adopts ``hexastack_auth.adapters.mfa_fastapi.create_mfa_router`` alongside
    progressive rollout policy helpers, ``require_recent_mfa`` step-up checks
    (returning HTTP 403 ``mfa_step_up_required``), and server-side hashed
    trusted-device management endpoints.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from hexastack_auth.adapters.mfa_fastapi import create_mfa_router
from hexastack_auth.adapters.mfa_memory import (
    InMemoryChallengeStore,
    InMemoryCredentialRepository,
    InMemoryTotpRepository,
)
from hexastack_auth.adapters.totp import StdlibTotpAdapter
from hexastack_auth.ports.mfa import (
    ChallengeStorePort,
    CredentialRepositoryPort,
    PasskeyPort,
    TotpPort,
    TotpRepositoryPort,
)

from hexaqueue_server.domain.mfa_policy import (
    MfaPolicyConfig,
    MfaPolicyMode,
    TrustedDeviceRecord,
    has_recent_mfa,
    hash_trusted_device_token,
    trusted_device_ttl_days,
)
from hexaqueue_server.ports.trusted_devices import TrustedDeviceStorePort

_MODE_RANK: dict[MfaPolicyMode, int] = {
    MfaPolicyMode.OPTIONAL: 0,
    MfaPolicyMode.NUDGE: 1,
    MfaPolicyMode.REQUIRED_FOR_ADMIN: 2,
    MfaPolicyMode.REQUIRED_ALL: 3,
}


def _resolve_min_mode() -> MfaPolicyMode | None:
    """Parse optional ``HEXAQUEUE_MFA_MIN_MODE`` deployment floor."""
    raw = os.environ.get("HEXAQUEUE_MFA_MIN_MODE", "").strip().lower()
    if not raw:
        return None
    try:
        return MfaPolicyMode(raw)
    except ValueError:
        return None


class InMemoryTrustedDeviceStore(TrustedDeviceStorePort):
    """Thread-safe in-memory trusted-device store for tests and single-process dev."""

    def __init__(self) -> None:
        """Initialize an empty trusted-device store."""
        self._lock = Lock()
        self._devices: dict[str, TrustedDeviceRecord] = {}
        self._by_hash: dict[str, str] = {}

    def save(self, record: TrustedDeviceRecord) -> None:
        """Store a trusted-device record indexed by ID and token hash.

        Args:
            record: ``TrustedDeviceRecord`` containing only SHA-256 ``token_hash``.
        """
        with self._lock:
            self._devices[record.device_id] = record
            self._by_hash[record.token_hash] = record.device_id

    def get_by_token_hash(self, token_hash: str) -> TrustedDeviceRecord | None:
        """Look up a trusted device by SHA-256 token hash.

        Args:
            token_hash: SHA-256 hex digest.

        Returns:
            Matching record or ``None``.
        """
        with self._lock:
            device_id = self._by_hash.get(token_hash)
            return self._devices.get(device_id) if device_id is not None else None

    def list_by_principal(self, principal_id: str) -> list[TrustedDeviceRecord]:
        """List all trusted-device records for ``principal_id``.

        Args:
            principal_id: Owning principal identifier.

        Returns:
            List of matching records.
        """
        with self._lock:
            return [
                rec
                for rec in self._devices.values()
                if rec.principal_id == principal_id
            ]

    def revoke(self, device_id: str, *, principal_id: str | None = None) -> bool:
        """Revoke a single trusted device record.

        Args:
            device_id: Record identifier.
            principal_id: Optional owner constraint.

        Returns:
            True if revoked, False otherwise.
        """
        with self._lock:
            existing = self._devices.get(device_id)
            if existing is None or existing.revoked_at is not None:
                return False
            if principal_id is not None and existing.principal_id != principal_id:
                return False
            self._devices[device_id] = existing.model_copy(
                update={"revoked_at": datetime.now(UTC).isoformat()}
            )
            return True

    def revoke_all_for_principal(self, principal_id: str) -> int:
        """Revoke all active trusted devices for ``principal_id``.

        Args:
            principal_id: Owning principal identifier.

        Returns:
            Number of records revoked.
        """
        now_iso = datetime.now(UTC).isoformat()
        count = 0
        with self._lock:
            for device_id, rec in list(self._devices.items()):
                if rec.principal_id == principal_id and rec.revoked_at is None:
                    self._devices[device_id] = rec.model_copy(
                        update={"revoked_at": now_iso}
                    )
                    count += 1
        return count


def issue_trusted_device(
    store: TrustedDeviceStorePort,
    config: MfaPolicyConfig,
    *,
    principal_id: str,
    label: str = "Browser",
    is_admin: bool = False,
    now: datetime | None = None,
) -> tuple[str, TrustedDeviceRecord] | None:
    """Create and persist a hashed trusted-device token if allowed by policy.

    Args:
        store: Trusted-device persistence store.
        config: Active ``MfaPolicyConfig``.
        principal_id: Owning principal identifier.
        label: User-facing browser/OS label.
        is_admin: Whether the principal holds administrative privileges.
        now: Optional explicit UTC timestamp for deterministic testing.

    Returns:
        Tuple of ``(raw_cookie_token, record)`` when permitted, or ``None`` if
        trusted devices are disabled for the principal's role.
    """
    ttl_days = trusted_device_ttl_days(config, is_admin=is_admin)
    if ttl_days <= 0:
        return None
    current = now if now is not None else datetime.now(UTC)
    raw_token = secrets.token_urlsafe(32)
    now_iso = current.isoformat()
    record = TrustedDeviceRecord(
        device_id=uuid4().hex,
        principal_id=principal_id,
        token_hash=hash_trusted_device_token(raw_token),
        label=label.strip() or "Browser",
        created_at=now_iso,
        last_used_at=now_iso,
        expires_at=(current + timedelta(days=ttl_days)).isoformat(),
    )
    store.save(record)
    return raw_token, record


def require_recent_mfa(
    max_age_seconds: int = 900,
) -> Callable[[Request], Any]:
    """FastAPI guard enforcing fresh MFA step-up verification on sensitive actions.

    Args:
        max_age_seconds: Maximum allowed age of ``mfa_verified_at`` in seconds.

    Returns:
        FastAPI dependency raising HTTP 403 ``mfa_step_up_required`` when the
        active session lacks a recent second-factor verification claim.
    """

    def _dependency(request: Request) -> None:
        claims = getattr(request.state, "auth_claims", None)
        if not isinstance(claims, dict) or not has_recent_mfa(
            claims, max_age_seconds=max_age_seconds
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "mfa_step_up_required",
                    "message": "Recent MFA verification is required for this action.",
                    "max_age_seconds": max_age_seconds,
                },
            )

    return _dependency


def create_server_mfa_router(
    *,
    policy: MfaPolicyConfig | None = None,
    trusted_device_store: TrustedDeviceStorePort | None = None,
    totp_port: TotpPort | None = None,
    totp_repo: TotpRepositoryPort | None = None,
    passkey_port: PasskeyPort | None = None,
    challenge_store: ChallengeStorePort | None = None,
    credential_repo: CredentialRepositoryPort | None = None,
    prefix: str = "/auth",
) -> APIRouter:
    """Mount ``hexastack-auth`` MFA/Passkey routes plus trusted-device management.

    Args:
        policy: Optional ``MfaPolicyConfig`` (defaults to ``NUDGE`` opt-in rollout).
        trusted_device_store: Optional ``TrustedDeviceStorePort`` implementation.
        totp_port: Optional ``TotpPort`` (defaults to ``StdlibTotpAdapter``).
        totp_repo: Optional ``TotpRepositoryPort`` (defaults to in-memory).
        passkey_port: Optional ``PasskeyPort`` enabling ``/passkeys/*`` routes.
        challenge_store: Optional ``ChallengeStorePort`` paired with ``passkey_port``.
        credential_repo: Optional ``CredentialRepositoryPort`` paired with ``passkey_port``.
        prefix: Route prefix (default ``"/auth"``).

    Returns:
        Configured FastAPI ``APIRouter``.
    """
    policy_state = {"current": policy or MfaPolicyConfig()}
    device_store = trusted_device_store or InMemoryTrustedDeviceStore()
    active_totp = totp_port or StdlibTotpAdapter()
    active_totp_repo = totp_repo or InMemoryTotpRepository()

    router = create_mfa_router(
        totp_port=active_totp,
        totp_repo=active_totp_repo,
        passkey_port=passkey_port,
        challenge_store=challenge_store
        or (InMemoryChallengeStore() if passkey_port else None),
        credential_repo=credential_repo
        or (InMemoryCredentialRepository() if passkey_port else None),
        prefix=prefix,
    )

    @router.get("/mfa/policy")
    def get_mfa_policy() -> dict[str, object]:
        """Return active progressive MFA rollout policy."""
        return policy_state["current"].model_dump()

    @router.put(
        "/mfa/policy",
        dependencies=[Depends(require_recent_mfa())],
    )
    def update_mfa_policy(payload: MfaPolicyConfig) -> dict[str, object]:
        """Update MFA rollout policy from Dashboard/CLI (requires fresh step-up MFA)."""
        min_mode = _resolve_min_mode()
        if min_mode is not None and _MODE_RANK[payload.mode] < _MODE_RANK[min_mode]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"MFA policy mode '{payload.mode}' is below the deployment floor "
                    f"'{min_mode}' (HEXAQUEUE_MFA_MIN_MODE)."
                ),
            )
        previous = policy_state["current"]
        updated = payload
        if (
            _MODE_RANK[payload.mode] >= _MODE_RANK[MfaPolicyMode.REQUIRED_FOR_ADMIN]
            and _MODE_RANK[previous.mode] < _MODE_RANK[payload.mode]
            and payload.grace_until is None
        ):
            updated = payload.model_copy(
                update={
                    "grace_until": (datetime.now(UTC) + timedelta(days=14)).isoformat()
                }
            )
        policy_state["current"] = updated
        return {
            "previous": previous.model_dump(),
            "current": updated.model_dump(),
        }

    @router.get("/trusted-devices/{principal_id}")
    def list_trusted_devices(principal_id: str) -> dict[str, object]:
        """List trusted browser devices (excluding token hashes) for a principal."""
        devices = device_store.list_by_principal(principal_id)
        return {
            "devices": [
                {
                    "device_id": d.device_id,
                    "label": d.label,
                    "created_at": d.created_at,
                    "last_used_at": d.last_used_at,
                    "expires_at": d.expires_at,
                    "revoked_at": d.revoked_at,
                }
                for d in devices
            ]
        }

    @router.delete("/trusted-devices/{principal_id}/{device_id}")
    def revoke_trusted_device(principal_id: str, device_id: str) -> dict[str, object]:
        """Revoke a single trusted browser device owned by ``principal_id``."""
        revoked = device_store.revoke(device_id, principal_id=principal_id)
        if not revoked:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Trusted device not found or already revoked.",
            )
        return {"revoked": True, "device_id": device_id}

    @router.delete("/trusted-devices/{principal_id}")
    def revoke_all_trusted_devices(principal_id: str) -> dict[str, object]:
        """Revoke all active trusted browser devices for ``principal_id``."""
        count = device_store.revoke_all_for_principal(principal_id)
        return {"revoked_count": count}

    return router


__all__ = [
    "create_server_mfa_router",
    "InMemoryTrustedDeviceStore",
    "issue_trusted_device",
    "require_recent_mfa",
]
