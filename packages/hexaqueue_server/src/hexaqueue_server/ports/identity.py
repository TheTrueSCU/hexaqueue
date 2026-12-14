"""External identity resolution port for mapping OIDC claims to local principals.

Notes/Architectural Intent:
    Decouples hexaqueue-server authentication dependencies from specific RBAC
    database implementations (SQLite, Oracle ADB, or in-memory test stores)
    while remaining compatible with hexaqueue-dashboard's RbacPolicyPort.
"""

from abc import ABC, abstractmethod


class ExternalIdentityResolverPort(ABC):
    """Port interface for resolving external provider identities to local principals."""

    @abstractmethod
    def find_principal_by_external_identity(
        self, provider: str, external_id: str
    ) -> str | None:
        """Resolve an active local principal ID from a linked external identity.

        Args:
            provider: Canonical lowercase provider name (e.g. ``'github'``).
            external_id: Immutable external provider user identifier.

        Returns:
            Active local ``principal_id`` string if linked and active, otherwise ``None``.

        Raises:
            OSError: If the underlying identity store cannot be accessed.

        Notes/Architectural Intent:
            Implementations must fail closed (return ``None``) when no link exists
            or when the linked principal is inactive.
        """


__all__ = [
    "ExternalIdentityResolverPort",
]
