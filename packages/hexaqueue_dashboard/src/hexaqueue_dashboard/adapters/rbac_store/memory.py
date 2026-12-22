"""Thread-local in-memory RBAC policy store adapter.

Notes/Architectural Intent:
    Implements ``RbacPolicyPort`` for hermetic testing and ephemeral runs.
"""

from __future__ import annotations

from hexaqueue_core.domain.rbac import (
    ApiTokenSpec,
    AuditLogEntry,
    CliSessionRecord,
    TeamMembership,
    TeamSpec,
)
from hexaqueue_dashboard.domain.rbac import ExternalIdentityLink, RbacPrincipal
from hexaqueue_dashboard.ports.rbac import RbacPolicyPort


class InMemoryRbacPolicyAdapter(RbacPolicyPort):
    """Thread-local in-memory implementation of RbacPolicyPort."""

    def __init__(self, initial: list[RbacPrincipal] | None = None) -> None:
        """Initialize the in-memory store with optional seed principals."""
        self._store: dict[str, RbacPrincipal] = {}
        self._external_identities: dict[tuple[str, str], ExternalIdentityLink] = {}
        self._tokens: dict[str, ApiTokenSpec] = {}
        self._audit_log: list[AuditLogEntry] = []
        self._cli_sessions: dict[str, CliSessionRecord] = {}
        self._teams: dict[str, TeamSpec] = {}
        self._team_memberships: dict[tuple[str, str], TeamMembership] = {}
        for item in initial or []:
            self._store[item.principal_id] = item

    def get_principal(self, principal_id: str) -> RbacPrincipal | None:
        """Return principal by ID or None if missing."""
        return self._store.get(principal_id)

    def upsert_principal(self, principal: RbacPrincipal) -> None:
        """Insert or replace a principal record."""
        self._store[principal.principal_id] = principal

    def list_principals(self) -> list[RbacPrincipal]:
        """Return all principals sorted by principal_id."""
        return [self._store[k] for k in sorted(self._store)]

    def delete_principal(self, principal_id: str) -> bool:
        """Remove a principal record if present."""
        removed = self._store.pop(principal_id, None) is not None
        if removed:
            for key in [
                k
                for k, v in self._external_identities.items()
                if v.principal_id == principal_id
            ]:
                del self._external_identities[key]
            for mkey in [k for k in self._team_memberships if k[1] == principal_id]:
                del self._team_memberships[mkey]
        return removed

    def link_external_identity(self, link: ExternalIdentityLink) -> None:
        """Link an external identity to an existing in-memory principal."""
        if link.principal_id not in self._store:
            raise KeyError(f"Principal '{link.principal_id}' does not exist.")
        provider = link.provider.strip().lower()
        key = (provider, link.external_id.strip())
        existing = self._external_identities.get(key)
        if existing is not None and existing.principal_id != link.principal_id:
            raise ValueError(
                f"External identity '{provider}:{link.external_id}' is already linked "
                f"to principal '{existing.principal_id}'."
            )
        # Enforce at most one link per (principal_id, provider)
        for old_key in [
            k
            for k, v in self._external_identities.items()
            if v.principal_id == link.principal_id and k[0] == provider
        ]:
            del self._external_identities[old_key]
        self._external_identities[key] = link.model_copy(
            update={"provider": provider, "external_id": link.external_id.strip()}
        )

    def unlink_external_identity(self, principal_id: str, provider: str) -> bool:
        """Remove an external identity link for a principal and provider."""
        norm_provider = provider.strip().lower()
        to_remove = [
            k
            for k, v in self._external_identities.items()
            if v.principal_id == principal_id and k[0] == norm_provider
        ]
        for key in to_remove:
            del self._external_identities[key]
        return bool(to_remove)

    def get_external_identities(self, principal_id: str) -> list[ExternalIdentityLink]:
        """Return external identity links for a principal sorted by provider."""
        return sorted(
            (
                v
                for v in self._external_identities.values()
                if v.principal_id == principal_id
            ),
            key=lambda item: item.provider,
        )

    def find_principal_by_external_identity(
        self, provider: str, external_id: str
    ) -> RbacPrincipal | None:
        """Resolve an RBAC principal from a linked external identity."""
        link = self._external_identities.get(
            (provider.strip().lower(), external_id.strip())
        )
        if link is None:
            return None
        return self._store.get(link.principal_id)

    def create_api_token(self, token: ApiTokenSpec) -> None:
        """Persist a scoped API token in memory."""
        if token.principal_id not in self._store:
            msg = f"Unknown principal_id: {token.principal_id}"
            raise KeyError(msg)
        self._tokens[token.token_id] = token

    def get_api_token_by_prefix(self, token_prefix: str) -> ApiTokenSpec | None:
        """Look up an API token by its prefix in memory."""
        for token in self._tokens.values():
            if token.token_prefix == token_prefix:
                return token
        return None

    def list_api_tokens(self, principal_id: str | None = None) -> list[ApiTokenSpec]:
        """List API tokens sorted by created_at descending."""
        items = [
            t
            for t in self._tokens.values()
            if principal_id is None or t.principal_id == principal_id
        ]
        return sorted(items, key=lambda t: t.created_at, reverse=True)

    def revoke_api_token(self, token_id: str, revoked_at: str) -> bool:
        """Revoke an API token in memory."""
        existing = self._tokens.get(token_id)
        if existing is None or not existing.is_active:
            return False
        self._tokens[token_id] = existing.model_copy(
            update={"is_active": False, "revoked_at": revoked_at}
        )
        return True

    def record_audit_event(self, entry: AuditLogEntry) -> None:
        """Append an audit log entry in memory."""
        self._audit_log.append(entry)

    def list_audit_events(
        self, actor_id: str | None = None, limit: int = 100
    ) -> list[AuditLogEntry]:
        """Return recent audit log entries most-recent first."""
        items = [
            e for e in self._audit_log if actor_id is None or e.actor_id == actor_id
        ]
        return list(reversed(items))[:limit]

    def create_cli_session(self, session: CliSessionRecord) -> None:
        """Persist an authenticated CLI/workstation session in memory."""
        if session.principal_id not in self._store:
            msg = f"Unknown principal_id: {session.principal_id}"
            raise KeyError(msg)
        self._cli_sessions[session.session_id] = session

    def list_cli_sessions(
        self, principal_id: str | None = None, *, include_revoked: bool = False
    ) -> list[CliSessionRecord]:
        """List CLI sessions for a principal (or all when principal_id is None)."""
        items = [
            s
            for s in self._cli_sessions.values()
            if (principal_id is None or s.principal_id == principal_id)
            and (include_revoked or s.status != "revoked")
        ]
        return sorted(items, key=lambda s: s.issued_at, reverse=True)

    def suspend_cli_session(
        self, session_id: str, principal_id: str | None = None
    ) -> bool:
        """Suspend an active CLI session in memory."""
        existing = self._cli_sessions.get(session_id)
        if (
            existing is None
            or (principal_id is not None and existing.principal_id != principal_id)
            or existing.status != "active"
        ):
            return False
        self._cli_sessions[session_id] = existing.model_copy(
            update={"status": "suspended", "is_active": False}
        )
        return True

    def resume_cli_session(
        self, session_id: str, principal_id: str | None = None
    ) -> bool:
        """Resume a suspended CLI session in memory."""
        existing = self._cli_sessions.get(session_id)
        if (
            existing is None
            or (principal_id is not None and existing.principal_id != principal_id)
            or existing.status != "suspended"
        ):
            return False
        self._cli_sessions[session_id] = existing.model_copy(
            update={"status": "active", "is_active": True}
        )
        return True

    def revoke_cli_session(
        self, session_id: str, principal_id: str | None, revoked_at: str
    ) -> bool:
        """Revoke a CLI session in memory."""
        existing = self._cli_sessions.get(session_id)
        if (
            existing is None
            or (principal_id is not None and existing.principal_id != principal_id)
            or existing.status == "revoked"
        ):
            return False
        self._cli_sessions[session_id] = existing.model_copy(
            update={"status": "revoked", "is_active": False, "revoked_at": revoked_at}
        )
        return True

    def revoke_all_cli_sessions(self, principal_id: str, revoked_at: str) -> int:
        """Revoke all non-revoked CLI sessions for a principal in memory."""
        count = 0
        for sid, existing in list(self._cli_sessions.items()):
            if existing.principal_id == principal_id and existing.status != "revoked":
                self._cli_sessions[sid] = existing.model_copy(
                    update={
                        "status": "revoked",
                        "is_active": False,
                        "revoked_at": revoked_at,
                    }
                )
                count += 1
        return count

    def is_jti_revoked(self, jti: str) -> bool:
        """Return True if a JWT jti belongs to a suspended or revoked CLI session."""
        return any(
            s.jti == jti and (not s.is_active or s.status != "active")
            for s in self._cli_sessions.values()
        )

    def create_team(self, team: TeamSpec) -> None:
        """Insert or update a team in memory."""
        self._teams[team.team_id] = team

    def get_team(self, team_id: str) -> TeamSpec | None:
        """Return team specification by ID or None."""
        return self._teams.get(team_id)

    def list_teams(self) -> list[TeamSpec]:
        """Return all teams sorted by team_id."""
        return [self._teams[k] for k in sorted(self._teams)]

    def delete_team(self, team_id: str) -> bool:
        """Delete a team and cascade-remove its memberships."""
        removed = self._teams.pop(team_id, None) is not None
        if removed:
            for mkey in [k for k in self._team_memberships if k[0] == team_id]:
                del self._team_memberships[mkey]
        return removed

    def upsert_team_membership(self, membership: TeamMembership) -> None:
        """Add or update a principal's role within an existing team."""
        if membership.team_id not in self._teams:
            raise KeyError(f"Team '{membership.team_id}' does not exist.")
        if membership.principal_id not in self._store:
            raise KeyError(f"Principal '{membership.principal_id}' does not exist.")
        self._team_memberships[(membership.team_id, membership.principal_id)] = (
            membership
        )

    def remove_team_membership(self, team_id: str, principal_id: str) -> bool:
        """Remove a principal's membership from a team."""
        return self._team_memberships.pop((team_id, principal_id), None) is not None

    def list_team_members(self, team_id: str) -> list[TeamMembership]:
        """Return all members of a team sorted by principal_id."""
        return sorted(
            (m for (tid, _), m in self._team_memberships.items() if tid == team_id),
            key=lambda m: m.principal_id,
        )

    def list_principal_teams(self, principal_id: str) -> list[TeamMembership]:
        """Return all team memberships for a principal sorted by team_id."""
        return sorted(
            (
                m
                for (_, pid), m in self._team_memberships.items()
                if pid == principal_id
            ),
            key=lambda m: m.team_id,
        )


__all__ = ["InMemoryRbacPolicyAdapter"]
