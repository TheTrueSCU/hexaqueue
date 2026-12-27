"""Abstract persistence port for server-side trusted browser devices (#353).

Notes/Architectural Intent:
    Separates opaque trusted-device storage from concrete engines (in-memory,
    SQLite, Oracle ADB). Implementations store SHA-256 token hashes only and
    never bypass step-up MFA for sensitive admin actions.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from hexaqueue_server.domain.mfa_policy import TrustedDeviceRecord


class TrustedDeviceStorePort(ABC):
    """Abstract store for ``TrustedDeviceRecord`` rows."""

    @abstractmethod
    def save(self, record: TrustedDeviceRecord) -> None:
        """Persist a newly issued trusted-device record.

        Args:
            record: Trusted device record containing only ``token_hash``.
        """

    @abstractmethod
    def get_by_token_hash(self, token_hash: str) -> TrustedDeviceRecord | None:
        """Look up a trusted device by SHA-256 token hash.

        Args:
            token_hash: Lowercase SHA-256 hex digest of the cookie value.

        Returns:
            Matching ``TrustedDeviceRecord`` or ``None``.
        """

    @abstractmethod
    def list_by_principal(self, principal_id: str) -> list[TrustedDeviceRecord]:
        """List all trusted-device records belonging to ``principal_id``.

        Args:
            principal_id: Owning principal identifier.

        Returns:
            List of ``TrustedDeviceRecord`` entries.
        """

    @abstractmethod
    def revoke(self, device_id: str, *, principal_id: str | None = None) -> bool:
        """Revoke a single trusted device.

        Args:
            device_id: Record identifier.
            principal_id: Optional owner constraint preventing cross-user revocation.

        Returns:
            True if a device was found and revoked, False otherwise.
        """

    @abstractmethod
    def revoke_all_for_principal(self, principal_id: str) -> int:
        """Revoke all active trusted devices for ``principal_id``.

        Args:
            principal_id: Owning principal identifier.

        Returns:
            Count of devices transitioned to revoked state.
        """


__all__ = [
    "TrustedDeviceStorePort",
]
