"""Abstract port for Hexaqueue Dashboard RBAC principal and policy persistence.

Notes/Architectural Intent:
    Isolates `DashboardAuthManager` and RBAC administration routes from concrete
    storage engines (Oracle Autonomous DB, local SQLite, or in-memory stores).
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from hexaqueue_core.domain.rbac import (
    ApiTokenSpec,
    AuditLogEntry,
    CliSessionRecord,
    TeamMembership,
    TeamSpec,
)
from hexaqueue_dashboard.domain.rbac import (
    DeviceFlowPollResult,
    DeviceFlowStartResult,
    ExternalIdentityLink,
    RbacPrincipal,
)


class RbacPolicyPort(ABC):
    """Abstract repository port for persisting and querying RBAC principals.

    Notes/Architectural Intent:
        Enables swapping Oracle ADB (`OracleAdbRbacPolicyAdapter`) with a local
        SQLite database (`SqliteRbacPolicyAdapter`) or an in-memory store
        (`InMemoryRbacPolicyAdapter`) without changing auth or domain logic.
    """

    @abstractmethod
    def get_principal(self, principal_id: str) -> RbacPrincipal | None:
        """Fetch an RBAC principal by identifier.

        Args:
            principal_id: Unique principal name.

        Returns:
            Matching RbacPrincipal if found, otherwise None.
        """

    @abstractmethod
    def upsert_principal(self, principal: RbacPrincipal) -> None:
        """Create or update an RBAC principal record.

        Args:
            principal: RbacPrincipal to persist.
        """

    @abstractmethod
    def list_principals(self) -> list[RbacPrincipal]:
        """List all persisted RBAC principals.

        Returns:
            List of RbacPrincipal instances sorted by principal_id.
        """

    @abstractmethod
    def delete_principal(self, principal_id: str) -> bool:
        """Delete an RBAC principal by identifier.

        Args:
            principal_id: Target principal name.

        Returns:
            True if a record was removed, False if not found.
        """

    @abstractmethod
    def link_external_identity(self, link: ExternalIdentityLink) -> None:
        """Link an external identity provider account to an existing principal.

        Args:
            link: ExternalIdentityLink metadata (never contains raw tokens).

        Raises:
            KeyError: If the target principal does not exist.
            ValueError: If the external identity is already linked to another principal.
        """

    @abstractmethod
    def unlink_external_identity(self, principal_id: str, provider: str) -> bool:
        """Remove an external identity link for a principal and provider.

        Args:
            principal_id: Target principal name.
            provider: External identity provider (e.g. 'github').

        Returns:
            True if a link was removed, False if none existed.
        """

    @abstractmethod
    def get_external_identities(self, principal_id: str) -> list[ExternalIdentityLink]:
        """Return all external identity links attached to a principal.

        Args:
            principal_id: Target principal name.

        Returns:
            List of ExternalIdentityLink records ordered by provider.
        """

    @abstractmethod
    def find_principal_by_external_identity(
        self, provider: str, external_id: str
    ) -> RbacPrincipal | None:
        """Resolve an RBAC principal from an external provider identifier.

        Args:
            provider: External identity provider (e.g. 'github').
            external_id: Immutable provider user identifier.

        Returns:
            Matching RbacPrincipal if linked, otherwise None.
        """

    @abstractmethod
    def create_api_token(self, token: ApiTokenSpec) -> None:
        """Persist a scoped API/bot token bound to an existing principal.

        Args:
            token: Scoped ApiTokenSpec record.

        Raises:
            KeyError: If ``token.principal_id`` does not exist.
        """

    @abstractmethod
    def get_api_token_by_prefix(self, token_prefix: str) -> ApiTokenSpec | None:
        """Look up an API token by its non-secret prefix.

        Args:
            token_prefix: Token lookup prefix.

        Returns:
            Matching ApiTokenSpec if found, otherwise None.
        """

    @abstractmethod
    def list_api_tokens(self, principal_id: str | None = None) -> list[ApiTokenSpec]:
        """List API tokens, optionally filtered by owning principal.

        Args:
            principal_id: Optional owning principal ID filter.

        Returns:
            List of ApiTokenSpec records ordered by creation time descending.
        """

    @abstractmethod
    def revoke_api_token(self, token_id: str, revoked_at: str) -> bool:
        """Revoke an API token by identifier.

        Args:
            token_id: Unique token identifier.
            revoked_at: ISO-8601 UTC revocation timestamp.

        Returns:
            True if the token was found and revoked, False otherwise.
        """

    @abstractmethod
    def record_audit_event(self, entry: AuditLogEntry) -> None:
        """Append an authorization or mutation audit record.

        Args:
            entry: AuditLogEntry to persist.
        """

    @abstractmethod
    def list_audit_events(
        self, actor_id: str | None = None, limit: int = 100
    ) -> list[AuditLogEntry]:
        """Query recent audit ledger entries.

        Args:
            actor_id: Optional actor principal filter.
            limit: Maximum number of entries to return.

        Returns:
            List of AuditLogEntry records ordered most-recent first.
        """

    @abstractmethod
    def create_cli_session(self, session: CliSessionRecord) -> None:
        """Persist an authenticated CLI/workstation session record.

        Args:
            session: CliSessionRecord bound to an existing principal.

        Raises:
            KeyError: If ``session.principal_id`` does not exist.
        """

    @abstractmethod
    def list_cli_sessions(
        self, principal_id: str | None = None, *, include_revoked: bool = False
    ) -> list[CliSessionRecord]:
        """List CLI/workstation sessions for a principal, or all when ``principal_id`` is None.

        Args:
            principal_id: Owning principal identifier, or None for all principals (admin).
            include_revoked: Whether to include revoked sessions.

        Returns:
            List of CliSessionRecord ordered by issued_at descending.
        """

    @abstractmethod
    def suspend_cli_session(
        self, session_id: str, principal_id: str | None = None
    ) -> bool:
        """Temporarily suspend an active CLI/workstation session.

        Args:
            session_id: Target session identifier.
            principal_id: Optional owner filter (None = admin override).

        Returns:
            True if an active session was suspended, False otherwise.
        """

    @abstractmethod
    def resume_cli_session(
        self, session_id: str, principal_id: str | None = None
    ) -> bool:
        """Resume a suspended CLI/workstation session back to active.

        Args:
            session_id: Target session identifier.
            principal_id: Optional owner filter (None = admin override).

        Returns:
            True if a suspended session was resumed, False otherwise.
        """

    @abstractmethod
    def revoke_cli_session(
        self, session_id: str, principal_id: str | None, revoked_at: str
    ) -> bool:
        """Revoke a single CLI/workstation session.

        Args:
            session_id: Target session identifier.
            principal_id: Owning principal identifier, or None for admin override.
            revoked_at: ISO-8601 UTC revocation timestamp.

        Returns:
            True if a non-revoked session was revoked, False otherwise.
        """

    @abstractmethod
    def revoke_all_cli_sessions(self, principal_id: str, revoked_at: str) -> int:
        """Revoke all active CLI/workstation sessions for ``principal_id``.

        Args:
            principal_id: Owning principal identifier.
            revoked_at: ISO-8601 UTC revocation timestamp.

        Returns:
            Count of sessions revoked.
        """

    @abstractmethod
    def is_jti_revoked(self, jti: str) -> bool:
        """Return True if a JWT ``jti`` corresponds to a revoked session."""

    @abstractmethod
    def create_team(self, team: TeamSpec) -> None:
        """Persist or update a team specification (#383).

        Args:
            team: Canonical ``TeamSpec`` to create or update.
        """

    @abstractmethod
    def get_team(self, team_id: str) -> TeamSpec | None:
        """Return a team specification by ID, or ``None`` if absent."""

    @abstractmethod
    def list_teams(self) -> list[TeamSpec]:
        """Return all teams sorted by ``team_id``."""

    @abstractmethod
    def delete_team(self, team_id: str) -> bool:
        """Delete a team and cascade-remove its memberships.

        Returns:
            True if the team existed and was deleted.
        """

    @abstractmethod
    def upsert_team_membership(self, membership: TeamMembership) -> None:
        """Add or update a principal's membership and role within a team.

        Args:
            membership: ``TeamMembership`` binding ``(team_id, principal_id)`` to role.
        """

    @abstractmethod
    def remove_team_membership(self, team_id: str, principal_id: str) -> bool:
        """Remove a principal from a team.

        Returns:
            True if a membership existed and was removed.
        """

    @abstractmethod
    def list_team_members(self, team_id: str) -> list[TeamMembership]:
        """Return all memberships belonging to ``team_id`` sorted by ``principal_id``."""

    @abstractmethod
    def list_principal_teams(self, principal_id: str) -> list[TeamMembership]:
        """Return all team memberships for ``principal_id`` sorted by ``team_id``."""


class ExternalIdentityProviderPort(ABC):
    """Abstract port for OAuth Device Flow external identity providers.

    Notes/Architectural Intent:
        Allows `/auth/me/{provider}/device-start` and `.../device-poll` routes
        to dispatch uniformly across GitHub, GitLab, or other RFC 8628 providers
        without coupling auth routes to a specific vendor client.
    """

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Canonical lowercase provider identifier (e.g. 'github', 'gitlab')."""

    @property
    @abstractmethod
    def is_configured(self) -> bool:
        """Return True when required provider credentials/client ID are configured."""

    @abstractmethod
    def start(self) -> DeviceFlowStartResult:
        """Initiate an OAuth Device Flow session.

        Returns:
            DeviceFlowStartResult containing public verification URI and user code.
        """

    @abstractmethod
    def poll_and_fetch_user(self, device_code: str) -> DeviceFlowPollResult:
        """Poll once for authorization and fetch only non-secret user metadata.

        Args:
            device_code: Transient device code returned by `start()`.

        Returns:
            DeviceFlowPollResult; raw provider access tokens must be discarded.
        """


__all__ = [
    "ExternalIdentityProviderPort",
    "RbacPolicyPort",
]
