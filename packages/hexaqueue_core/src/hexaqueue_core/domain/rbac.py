"""Canonical RBAC roles, permissions, bitmask hierarchy, and DTO redaction.

Notes/Architectural Intent:
    Defines the single source of truth for Hexaqueue's permission-driven RBAC
    model (#181): a `Role(IntFlag)` bitmask with explicit implication rules,
    canonical dot-notation `Permission` constants, `AuthzContext`, `ApiTokenSpec`
    for scoped bot/CI tokens, `AuditLogEntry`, and server-side CSP DTO
    redaction (`csp.inspect_native`). Pure domain module with zero transport or
    database dependencies.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import IntFlag, StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Role(IntFlag):
    """Bitmask of canonical Hexaqueue RBAC roles.

    Notes/Architectural Intent:
        Encoded as an ``IntFlag`` so role implications (e.g. ``ADMIN`` implies
        all lower roles, ``OPERATOR`` implies ``USER | VIEWER``) compile via
        bitwise OR into a single integer mask on ``AuthzContext``.
    """

    NONE = 0
    VIEWER = 1 << 0
    USER = 1 << 1
    TEAM_LEAD = 1 << 2
    FINOPS = 1 << 3
    AUDITOR = 1 << 4
    OPERATOR = 1 << 5
    ADMIN = 1 << 6


ROLE_IMPLICATIONS: dict[Role, Role] = {
    Role.NONE: Role.NONE,
    Role.VIEWER: Role.VIEWER,
    Role.USER: Role.USER | Role.VIEWER,
    Role.TEAM_LEAD: Role.TEAM_LEAD | Role.USER | Role.VIEWER,
    Role.FINOPS: Role.FINOPS | Role.VIEWER,
    Role.AUDITOR: Role.AUDITOR | Role.VIEWER,
    Role.OPERATOR: Role.OPERATOR | Role.USER | Role.VIEWER,
    Role.ADMIN: (
        Role.ADMIN
        | Role.OPERATOR
        | Role.TEAM_LEAD
        | Role.FINOPS
        | Role.AUDITOR
        | Role.USER
        | Role.VIEWER
    ),
}

_ROLE_NAME_TO_FLAG: dict[str, Role] = {
    "guest": Role.NONE,
    "none": Role.NONE,
    "viewer": Role.VIEWER,
    "user": Role.USER,
    "ci": Role.USER,
    "team_lead": Role.TEAM_LEAD,
    "finops": Role.FINOPS,
    "auditor": Role.AUDITOR,
    "operator": Role.OPERATOR,
    "admin": Role.ADMIN,
    "cluster-admin": Role.ADMIN,
}

_FLAG_TO_ROLE_NAME: dict[Role, str] = {
    Role.VIEWER: "viewer",
    Role.USER: "user",
    Role.TEAM_LEAD: "team_lead",
    Role.FINOPS: "finops",
    Role.AUDITOR: "auditor",
    Role.OPERATOR: "operator",
    Role.ADMIN: "admin",
}


class Permission(StrEnum):
    """Canonical dot-notation RBAC permissions across Hexaqueue."""

    # Runs, Jobs & Interactive Execution
    RUNS_READ_OWN = "runs.read.own"
    RUNS_READ_PROJECT = "runs.read.project"
    RUNS_READ_ANY = "runs.read.any"
    RUNS_SUBMIT = "runs.submit"
    SUITES_SUBMIT = "suites.submit"
    JOBS_READ_OWN = "jobs.read.own"
    JOBS_READ_PROJECT = "jobs.read.project"
    JOBS_READ_ANY = "jobs.read.any"
    JOBS_SUBMIT = "jobs.submit"
    JOBS_MANAGE_OWN = "jobs.manage.own"
    JOBS_MANAGE_PROJECT = "jobs.manage.project"
    JOBS_MANAGE_ANY = "jobs.manage.any"
    JOBS_CANCEL_OWN = "jobs.cancel.own"
    JOBS_CANCEL_PROJECT = "jobs.cancel.project"
    JOBS_CANCEL_ANY = "jobs.cancel.any"
    JOBS_EXEC_OWN = "jobs.exec.own"
    JOBS_EXEC_ANY = "jobs.exec.any"
    SCHEDULER_SIMULATE = "scheduler.simulate"

    # Logs & Audit
    LOGS_READ_OWN = "logs.read.own"
    LOGS_READ_PROJECT = "logs.read.project"
    LOGS_READ_ANY = "logs.read.any"
    LOGS_UPLOAD = "logs.upload"
    AUDIT_READ = "audit.read"

    # Collateral & CAS Storage
    COLLATERAL_READ_OWN = "collateral.read.own"
    COLLATERAL_READ_PROJECT = "collateral.read.project"
    COLLATERAL_READ_ANY = "collateral.read.any"
    COLLATERAL_WRITE = "collateral.write"
    COLLATERAL_WRITE_PERMANENT = "collateral.write.permanent"
    COLLATERAL_PIN = "collateral.pin"
    COLLATERAL_PROMOTE = "collateral.promote"
    COLLATERAL_DELETE_OWN = "collateral.delete.own"
    COLLATERAL_DELETE_ANY = "collateral.delete.any"
    COLLATERAL_PURGE_OWN = "collateral.purge.own"
    COLLATERAL_PURGE_ANY = "collateral.purge.any"
    COLLATERAL_GC_READ = "collateral.gc.read"
    COLLATERAL_GC_RUN = "collateral.gc.run"
    COLLATERAL_GC_WRITE = "collateral.gc.write"

    # Nodes, Topology & CSP Inspection
    NODES_READ = "nodes.read"
    NODES_REGISTER = "nodes.register"
    NODES_DRAIN = "nodes.drain"
    NODES_RECONCILE = "nodes.reconcile"
    NODES_SSH = "nodes.ssh"
    CSP_INSPECT_NATIVE = "csp.inspect_native"
    CLUSTER_TOPOLOGY_READ = "cluster.topology.read"
    CLUSTER_HEALTH_READ = "cluster.health.read"
    CLUSTER_INTAKE_WRITE = "cluster.intake.write"
    CLUSTER_CIRCUIT_BREAKER_WRITE = "cluster.circuit_breaker.write"
    CLUSTER_POOL_CEILING_WRITE = "cluster.pool_ceiling.write"
    CLUSTER_SETTINGS_READ = "cluster.settings.read"
    CLUSTER_SETTINGS_WRITE = "cluster.settings.write"

    # Budget, Fair-Share & FinOps
    BILLING_VIEW = "billing.view"
    BILLING_VIEW_OWN = "billing.view.own"
    BILLING_STRATEGY_WRITE = "billing.strategy.write"
    BILLING_LEDGER_WRITE = "billing.ledger.write"
    FAIRSHARE_READ_OWN = "fairshare.read.own"
    FAIRSHARE_READ_ANY = "fairshare.read.any"
    FAIRSHARE_WRITE_PROJECT = "fairshare.write.project"
    FAIRSHARE_WRITE_ANY = "fairshare.write.any"

    # Notifications, RBAC Admin & Operations
    NOTIFICATIONS_PREFS_READ = "notifications.prefs.read"
    NOTIFICATIONS_PREFS_WRITE = "notifications.prefs.write"
    NOTIFICATIONS_PREFS_WRITE_ALL = "notifications.prefs.write_all"
    NOTIFICATIONS_READ = "notifications.read"
    NOTIFICATIONS_WRITE = "notifications.write"
    RBAC_PRINCIPALS_MANAGE = "rbac.principals.manage"
    RBAC_TOKENS_OWN = "rbac.tokens.own"
    RBAC_TOKENS_ANY = "rbac.tokens.any"
    OPERATIONS_READ = "operations.read"
    OPERATIONS_CANCEL = "operations.cancel"


ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.NONE: frozenset(),
    Role.VIEWER: frozenset({Permission.RUNS_READ_ANY}),
    Role.USER: frozenset(
        {
            Permission.RUNS_READ_OWN,
            Permission.RUNS_SUBMIT,
            Permission.SUITES_SUBMIT,
            Permission.JOBS_READ_OWN,
            Permission.JOBS_SUBMIT,
            Permission.JOBS_MANAGE_OWN,
            Permission.JOBS_CANCEL_OWN,
            Permission.JOBS_EXEC_OWN,
            Permission.LOGS_READ_OWN,
            Permission.COLLATERAL_READ_OWN,
            Permission.COLLATERAL_WRITE,
            Permission.COLLATERAL_PIN,
            Permission.COLLATERAL_DELETE_OWN,
            Permission.COLLATERAL_PURGE_OWN,
            Permission.NODES_READ,
            Permission.NOTIFICATIONS_PREFS_READ,
            Permission.NOTIFICATIONS_PREFS_WRITE,
            Permission.RBAC_TOKENS_OWN,
            Permission.OPERATIONS_READ,
            Permission.OPERATIONS_CANCEL,
        }
    ),
    Role.TEAM_LEAD: frozenset(
        {
            Permission.RUNS_READ_PROJECT,
            Permission.JOBS_READ_PROJECT,
            Permission.JOBS_MANAGE_PROJECT,
            Permission.JOBS_CANCEL_PROJECT,
            Permission.SCHEDULER_SIMULATE,
            Permission.LOGS_READ_PROJECT,
            Permission.COLLATERAL_READ_PROJECT,
            Permission.BILLING_VIEW_OWN,
            Permission.FAIRSHARE_READ_OWN,
            Permission.FAIRSHARE_WRITE_PROJECT,
        }
    ),
    Role.FINOPS: frozenset(
        {
            Permission.CLUSTER_HEALTH_READ,
            Permission.BILLING_VIEW,
            Permission.BILLING_VIEW_OWN,
            Permission.FAIRSHARE_READ_ANY,
            Permission.NOTIFICATIONS_PREFS_READ,
            Permission.NOTIFICATIONS_PREFS_WRITE,
        }
    ),
    Role.AUDITOR: frozenset(
        {
            Permission.JOBS_READ_ANY,
            Permission.LOGS_READ_ANY,
            Permission.AUDIT_READ,
            Permission.COLLATERAL_READ_ANY,
            Permission.COLLATERAL_GC_READ,
            Permission.NODES_READ,
            Permission.CSP_INSPECT_NATIVE,
            Permission.CLUSTER_TOPOLOGY_READ,
            Permission.CLUSTER_HEALTH_READ,
            Permission.CLUSTER_SETTINGS_READ,
            Permission.BILLING_VIEW,
            Permission.FAIRSHARE_READ_ANY,
            Permission.NOTIFICATIONS_PREFS_READ,
            Permission.NOTIFICATIONS_PREFS_WRITE,
            Permission.NOTIFICATIONS_READ,
            Permission.OPERATIONS_READ,
        }
    ),
    Role.OPERATOR: frozenset(
        {
            Permission.JOBS_READ_ANY,
            Permission.JOBS_MANAGE_ANY,
            Permission.JOBS_CANCEL_ANY,
            Permission.JOBS_EXEC_ANY,
            Permission.SCHEDULER_SIMULATE,
            Permission.LOGS_READ_ANY,
            Permission.COLLATERAL_READ_ANY,
            Permission.COLLATERAL_WRITE_PERMANENT,
            Permission.COLLATERAL_PROMOTE,
            Permission.COLLATERAL_PURGE_ANY,
            Permission.COLLATERAL_GC_READ,
            Permission.COLLATERAL_GC_RUN,
            Permission.COLLATERAL_GC_WRITE,
            Permission.NODES_REGISTER,
            Permission.NODES_DRAIN,
            Permission.NODES_RECONCILE,
            Permission.NODES_SSH,
            Permission.CSP_INSPECT_NATIVE,
            Permission.CLUSTER_TOPOLOGY_READ,
            Permission.CLUSTER_HEALTH_READ,
            Permission.CLUSTER_INTAKE_WRITE,
            Permission.CLUSTER_SETTINGS_READ,
            Permission.FAIRSHARE_READ_ANY,
            Permission.NOTIFICATIONS_PREFS_WRITE_ALL,
            Permission.NOTIFICATIONS_READ,
        }
    ),
    Role.ADMIN: frozenset(
        {
            Permission.AUDIT_READ,
            Permission.COLLATERAL_DELETE_ANY,
            Permission.CLUSTER_CIRCUIT_BREAKER_WRITE,
            Permission.CLUSTER_POOL_CEILING_WRITE,
            Permission.CLUSTER_SETTINGS_WRITE,
            Permission.BILLING_STRATEGY_WRITE,
            Permission.BILLING_LEDGER_WRITE,
            Permission.FAIRSHARE_WRITE_ANY,
            Permission.NOTIFICATIONS_WRITE,
            Permission.RBAC_PRINCIPALS_MANAGE,
            Permission.RBAC_TOKENS_ANY,
        }
    ),
}

NATIVE_CSP_FIELDS: frozenset[str] = frozenset(
    {
        "arn",
        "availability_domain",
        "compartment_id",
        "instance_configuration_id",
        "instance_id",
        "native_pool_id",
        "ocid",
        "private_ip",
        "public_ip",
        "raw_capacity_response",
        "subnet_id",
        "trip_reason",
        "unblended_cost",
    }
)


def normalize_permission(permission: str) -> str:
    """Normalize legacy colon-delimited permission strings to dot-notation.

    Args:
        permission: Permission string (e.g. ``'jobs:cancel:any'`` or ``'jobs.cancel.any'``).

    Returns:
        Canonical dot-notation permission string.
    """
    cleaned = permission.strip()
    if ":" in cleaned and "." not in cleaned:
        return cleaned.replace(":", ".")
    return cleaned


def compile_role_mask(
    roles: Iterable[str | Role], *, expand_implications: bool = True
) -> Role:
    """Compile role names or flags into a single ``Role`` bitmask.

    Args:
        roles: Iterable of role names (case-insensitive) or ``Role`` flags.
        expand_implications: When True, apply ``ROLE_IMPLICATIONS`` via bitwise OR.

    Returns:
        Compiled ``Role`` bitmask.
    """
    mask = Role.NONE
    for entry in roles:
        if isinstance(entry, Role):
            flag = entry
        else:
            flag = _ROLE_NAME_TO_FLAG.get(str(entry).strip().lower(), Role.NONE)
        if expand_implications:
            mask |= ROLE_IMPLICATIONS.get(flag, flag)
        else:
            mask |= flag
    return mask


def roles_from_mask(mask: Role | int) -> frozenset[str]:
    """Convert a ``Role`` bitmask back into canonical lowercase role names.

    Args:
        mask: Integer or ``Role`` bitmask.

    Returns:
        Frozenset of canonical role names, or ``frozenset({"guest"})`` when empty.
    """
    resolved = Role(mask)
    names = {
        name for flag, name in _FLAG_TO_ROLE_NAME.items() if (resolved & flag) == flag
    }
    return frozenset(names) if names else frozenset({"guest"})


def effective_permissions_for_mask(
    role_mask: Role | int,
    explicit_permissions: Iterable[str] = (),
    *,
    active_role: str | None = None,
) -> frozenset[str]:
    """Compute effective dot-notation permissions for a role mask and explicit grants.

    Args:
        role_mask: Compiled ``Role`` bitmask for the principal.
        explicit_permissions: Additional explicit permissions attached to the principal/token.
        active_role: Optional UI/CLI step-down role filter (cannot escalate above ``role_mask``).

    Returns:
        Frozenset of effective permission strings.
    """
    effective_mask = Role(role_mask)
    if active_role is not None:
        step_down = compile_role_mask([active_role], expand_implications=True)
        effective_mask &= step_down

    perms: set[str] = set()
    for role_flag, role_perms in ROLE_PERMISSIONS.items():
        if role_flag != Role.NONE and (effective_mask & role_flag) == role_flag:
            perms.update(str(p) for p in role_perms)
    for raw in explicit_permissions:
        norm = normalize_permission(raw)
        if norm:
            perms.add(norm)
    return frozenset(perms)


class AuthzContext(BaseModel):
    """Immutable authorization context resolved for a single request or command.

    Notes/Architectural Intent:
        Replaces coarse ``(user_id, is_elevated)`` tuples across FastAPI, CQRS,
        CLI, and Dashboard boundaries with bitmask roles, dot-notation permissions,
        project scopes, and optional scoped bot token constraints.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    principal_id: str = Field(
        ..., min_length=1, description="Authenticated principal ID"
    )
    roles: frozenset[str] = Field(
        default_factory=lambda: frozenset({"guest"}),
        description="Effective canonical role names",
    )
    role_mask: int = Field(
        default=0, ge=0, description="Compiled Role(IntFlag) bitmask"
    )
    permissions: frozenset[str] = Field(
        default_factory=frozenset,
        description="Effective dot-notation permissions",
    )
    project_ids: frozenset[str] = Field(
        default_factory=frozenset,
        description="Projects/tenants where principal holds team_lead or member scope",
    )
    lead_team_ids: frozenset[str] = Field(
        default_factory=frozenset,
        description="Teams where principal holds lead role (derives Role.TEAM_LEAD bit)",
    )
    tenant_id: str | None = Field(default=None, description="Primary tenant/project ID")
    active_role: str | None = Field(
        default=None, description="Optional step-down active role for UI view switching"
    )
    token_id: str | None = Field(
        default=None, description="Scoped API/bot token ID when token-authenticated"
    )
    allowed_queues: frozenset[str] | None = Field(
        default=None, description="Optional queue allowlist for scoped bot tokens"
    )
    allowed_templates: frozenset[str] | None = Field(
        default=None, description="Optional template allowlist for scoped bot tokens"
    )
    max_concurrency: int | None = Field(
        default=None, ge=1, description="Optional concurrency cap for scoped bot tokens"
    )

    @property
    def is_elevated(self) -> bool:
        """Return True when the context holds Operator or Admin privileges."""
        return bool(self.role_mask & (Role.OPERATOR | Role.ADMIN)) or (
            "*" in self.permissions
        )

    @property
    def can_inspect_native(self) -> bool:
        """Return True when the context may view native CSP identifiers."""
        return self.has_permission(Permission.CSP_INSPECT_NATIVE)

    def has_permission(self, permission: str) -> bool:
        """Check whether this context holds a specific permission or wildcard.

        Args:
            permission: Dot-notation permission string.

        Returns:
            True if granted.
        """
        norm = normalize_permission(permission)
        return "*" in self.permissions or norm in self.permissions

    def has_any_permission(self, *permissions: str) -> bool:
        """Check whether this context holds at least one of the given permissions.

        Args:
            *permissions: Candidate permission strings.

        Returns:
            True if any candidate permission is granted.
        """
        return any(self.has_permission(p) for p in permissions)

    def has_role_mask(self, allowed: Role) -> bool:
        """Check whether ``role_mask`` intersects ``allowed``."""
        return bool(self.role_mask & int(allowed))

    def has_team_access(self, team_id: str) -> bool:
        """Return True if principal is elevated or belongs to ``team_id``."""
        cleaned = team_id.strip()
        if not cleaned:
            return False
        return (
            self.is_elevated
            or cleaned in self.project_ids
            or cleaned in self.lead_team_ids
        )

    def is_team_lead(self, team_id: str) -> bool:
        """Return True if principal is elevated or designated ``lead`` of ``team_id``."""
        cleaned = team_id.strip()
        if not cleaned:
            return False
        return self.is_elevated or cleaned in self.lead_team_ids

    @classmethod
    def from_roles(
        cls,
        principal_id: str,
        roles: Iterable[str | Role],
        *,
        explicit_permissions: Iterable[str] = (),
        project_ids: Iterable[str] = (),
        lead_team_ids: Iterable[str] = (),
        tenant_id: str | None = None,
        active_role: str | None = None,
    ) -> AuthzContext:
        """Construct an ``AuthzContext`` by compiling roles and implications.

        Args:
            principal_id: Authenticated principal identifier.
            roles: Assigned role names or flags.
            explicit_permissions: Additional explicit permissions.
            project_ids: Scoped project/tenant identifiers (all team memberships).
            lead_team_ids: Teams where the principal is designated ``lead``. When
                non-empty, automatically sets the ``Role.TEAM_LEAD`` role bit.
            tenant_id: Primary tenant identifier.
            active_role: Optional step-down view role.

        Returns:
            Compiled frozen ``AuthzContext``.
        """
        norm_lead_teams = frozenset(t.strip() for t in lead_team_ids if t and t.strip())
        norm_projects = (
            frozenset(t.strip() for t in project_ids if t and t.strip())
            | norm_lead_teams
        )
        effective_input_roles: tuple[str | Role, ...] = (
            (*roles, Role.TEAM_LEAD) if norm_lead_teams else tuple(roles)
        )
        mask = compile_role_mask(effective_input_roles, expand_implications=True)
        if active_role is not None:
            effective_mask = mask & compile_role_mask(
                [active_role], expand_implications=True
            )
        else:
            effective_mask = mask
        effective_roles = roles_from_mask(effective_mask)
        effective_perms = effective_permissions_for_mask(
            effective_mask, explicit_permissions
        )
        return cls(
            principal_id=principal_id,
            roles=effective_roles,
            role_mask=int(effective_mask),
            permissions=effective_perms,
            project_ids=norm_projects,
            lead_team_ids=norm_lead_teams,
            tenant_id=tenant_id,
            active_role=active_role,
        )


class ApiTokenSpec(BaseModel):
    """Scoped Service Account / Bot API token specification.

    Notes/Architectural Intent:
        Replaces broad cluster-wide CI grants with least-privilege tokens bound
        to explicit permissions, queue/template allowlists, concurrency caps,
        and expiration timestamps.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    token_id: str = Field(..., min_length=1, description="Unique token identifier")
    principal_id: str = Field(..., min_length=1, description="Owning principal ID")
    name: str = Field(..., min_length=1, description="Human-readable token label")
    token_prefix: str = Field(..., min_length=1, description="Non-secret lookup prefix")
    hashed_secret: str = Field(..., min_length=1, description="PBKDF2 secret hash")
    permissions: frozenset[str] = Field(
        default_factory=frozenset, description="Explicit permission subset"
    )
    allowed_queues: frozenset[str] = Field(
        default_factory=frozenset, description="Allowed target queues (empty = any)"
    )
    allowed_templates: frozenset[str] = Field(
        default_factory=frozenset, description="Allowed job templates (empty = any)"
    )
    max_concurrency: int | None = Field(
        default=None, ge=1, description="Optional concurrent job limit"
    )
    expires_at: str | None = Field(
        default=None, description="Optional ISO-8601 UTC expiration timestamp"
    )
    created_at: str = Field(..., min_length=1, description="ISO-8601 UTC creation time")
    revoked_at: str | None = Field(
        default=None, description="ISO-8601 UTC revocation timestamp if revoked"
    )
    is_active: bool = Field(default=True, description="Whether token is active")


class CliSessionRecord(BaseModel):
    """Authenticated CLI/workstation session record linked to a JWT ``jti``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    session_id: str = Field(..., min_length=1, description="Unique session ID")
    principal_id: str = Field(..., min_length=1, description="Owning principal ID")
    device_label: str = Field(
        ..., min_length=1, description="Workstation hostname / context label"
    )
    os_name: str = Field(default="unknown", description="Client operating system label")
    client_ip: str = Field(default="unknown", description="Observed client IP address")
    jti: str = Field(..., min_length=1, description="Unique JWT token ID")
    status: str = Field(
        default="active",
        pattern="^(active|suspended|revoked)$",
        description="Session lifecycle state (active, suspended, revoked)",
    )
    issued_at: str = Field(..., min_length=1, description="ISO-8601 UTC issued time")
    expires_at: str = Field(..., min_length=1, description="ISO-8601 UTC expiry time")
    last_seen_at: str = Field(..., min_length=1, description="ISO-8601 UTC last seen")
    revoked_at: str | None = Field(
        default=None, description="ISO-8601 UTC revocation timestamp if revoked"
    )
    is_active: bool = Field(default=True, description="Whether session is active")


class AuditLogEntry(BaseModel):
    """Structured authorization and mutation audit ledger record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str = Field(..., min_length=1, description="Unique audit event ID")
    timestamp: str = Field(..., min_length=1, description="ISO-8601 UTC timestamp")
    actor_id: str = Field(..., min_length=1, description="Acting principal ID")
    action: str = Field(..., min_length=1, description="Permission or action name")
    resource_type: str = Field(..., min_length=1, description="Target resource type")
    resource_id: str = Field(
        ..., min_length=1, description="Target resource identifier"
    )
    outcome: str = Field(..., pattern="^(allow|deny)$", description="Decision outcome")
    reason: str = Field(default="", description="Human-readable decision rationale")
    metadata: dict[str, object] = Field(
        default_factory=dict, description="Non-secret contextual attributes"
    )


def redact_native_csp_fields(
    payload: object, *, allow_native: bool, extra_fields: Iterable[str] = ()
) -> object:
    """Recursively strip native CSP fields from serialized DTOs unless authorized.

    Args:
        payload: Arbitrary JSON-serializable dict, list, or scalar value.
        allow_native: When True (caller holds ``csp.inspect_native``), return unmodified.
        extra_fields: Optional additional field names to strip when ``allow_native`` is False.

    Returns:
        Redacted copy of ``payload`` when ``allow_native`` is False, otherwise ``payload``.
    """
    if allow_native:
        return payload
    blocked = NATIVE_CSP_FIELDS | frozenset(extra_fields)
    if isinstance(payload, Mapping):
        return {
            key: redact_native_csp_fields(
                value, allow_native=False, extra_fields=extra_fields
            )
            for key, value in payload.items()
            if key not in blocked
        }
    if isinstance(payload, list):
        return [
            redact_native_csp_fields(
                item, allow_native=False, extra_fields=extra_fields
            )
            for item in payload
        ]
    return payload


class TeamSpec(BaseModel):
    """Canonical team/resource-partition specification (#383).

    Notes/Architectural Intent:
        Teams carve up soft-isolated capacity and fair-share quotas while
        supporting M:N principal memberships with per-team ``lead`` / ``member``
        roles.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    team_id: str = Field(..., min_length=1, description="Unique team slug identifier")
    name: str = Field(..., min_length=1, description="Human-readable team name")
    description: str = Field(default="", description="Optional team description")
    created_at: str = Field(default="", description="ISO-8601 creation timestamp")


class TeamMembership(BaseModel):
    """Principal membership binding within a team with per-team role (#383).

    Notes/Architectural Intent:
        A principal may belong to multiple teams simultaneously, holding
        ``lead`` in one team and ``member`` in another. Holding ``lead`` in
        any team derives the coarse ``Role.TEAM_LEAD`` bit on ``AuthzContext``;
        granular permissions verify the target ``team_id``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    team_id: str = Field(..., min_length=1, description="Target team identifier")
    principal_id: str = Field(
        ..., min_length=1, description="Member principal identifier"
    )
    role: Literal["lead", "member"] = Field(
        default="member", description="Per-team role ('lead' or 'member')"
    )
    created_at: str = Field(default="", description="ISO-8601 creation timestamp")


__all__ = [
    "ApiTokenSpec",
    "AuditLogEntry",
    "AuthzContext",
    "CliSessionRecord",
    "compile_role_mask",
    "effective_permissions_for_mask",
    "NATIVE_CSP_FIELDS",
    "normalize_permission",
    "Permission",
    "redact_native_csp_fields",
    "Role",
    "ROLE_IMPLICATIONS",
    "ROLE_PERMISSIONS",
    "roles_from_mask",
    "TeamMembership",
    "TeamSpec",
]
