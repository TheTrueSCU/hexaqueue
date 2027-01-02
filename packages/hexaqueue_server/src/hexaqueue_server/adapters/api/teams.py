"""REST API router for first-class teams and M:N team memberships (#383).

Notes/Architectural Intent:
    Uses the coarse ``AuthzContext`` role flags alongside granular per-team
    checks (``has_team_access``, ``is_team_lead``) so derived ``team_lead``
    users can manage only the teams they lead while admins/operators oversee
    all teams.
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from hexaqueue_core.domain.rbac import (
    AuditLogEntry,
    AuthzContext,
    TeamMembership,
    TeamSpec,
)
from hexaqueue_server.adapters.api.auth import get_authz_context


class TeamCreateRequest(BaseModel):
    """Payload to create or update a team."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    team_id: str = Field(..., min_length=1, max_length=128)
    name: str = Field(..., min_length=1, max_length=256)
    description: str = Field(default="", max_length=1024)


class TeamMemberUpsertRequest(BaseModel):
    """Payload to add a member or update their per-team role."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Literal["lead", "member"] = Field(default="member")


class TeamDetailResponse(BaseModel):
    """Team metadata bundled with its current member list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    team: TeamSpec
    members: list[TeamMembership] = Field(default_factory=list)


def _get_team_store(request: Request) -> Any:
    """Resolve an ``rbac_store`` implementing team CRUD from ``app.state``."""
    state = getattr(getattr(request, "app", None), "state", None)
    store = getattr(state, "rbac_store", None)
    required = (
        "create_team",
        "get_team",
        "list_teams",
        "delete_team",
        "upsert_team_membership",
        "remove_team_membership",
        "list_team_members",
    )
    if store is None or not all(hasattr(store, attr) for attr in required):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Team management store is not configured on this controller.",
        )
    return store


def _require_admin_or_operator(ctx: AuthzContext) -> None:
    if not ctx.is_elevated:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Operator or admin privileges are required for this action.",
        )


def _record_team_audit(
    store: Any,
    ctx: AuthzContext,
    *,
    action: str,
    resource_type: str,
    resource_id: str,
    reason: str,
    metadata: dict[str, object] | None = None,
) -> None:
    """Record a team or membership mutation when the backing store supports auditing."""
    record_fn = getattr(store, "record_audit_event", None)
    if not callable(record_fn):
        return
    record_fn(
        AuditLogEntry(
            event_id=f"aud-{uuid4().hex[:12]}",
            timestamp=datetime.now(UTC).isoformat(),
            actor_id=ctx.principal_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome="allow",
            reason=reason,
            metadata=metadata or {},
        )
    )


def create_teams_router() -> APIRouter:
    """Construct APIRouter for ``/teams`` endpoints."""
    router = APIRouter(prefix="/teams", tags=["teams"])

    @router.get("", response_model=list[TeamSpec], summary="List accessible teams")
    def list_teams(
        ctx: Annotated[AuthzContext, Depends(get_authz_context)],
        request: Request = cast("Request", None),
    ) -> list[TeamSpec]:
        store = _get_team_store(request)
        teams: list[TeamSpec] = store.list_teams()
        if ctx.is_elevated or "auditor" in ctx.roles:
            return teams
        return [t for t in teams if ctx.has_team_access(t.team_id)]

    @router.post(
        "",
        response_model=TeamSpec,
        status_code=status.HTTP_201_CREATED,
        summary="Create a team",
    )
    def create_team(
        body: TeamCreateRequest,
        ctx: Annotated[AuthzContext, Depends(get_authz_context)],
        request: Request = cast("Request", None),
    ) -> TeamSpec:
        _require_admin_or_operator(ctx)
        store = _get_team_store(request)
        spec = TeamSpec(
            team_id=body.team_id.strip(),
            name=body.name.strip(),
            description=body.description.strip(),
            created_at=datetime.now(UTC).isoformat(),
        )
        store.create_team(spec)
        _record_team_audit(
            store,
            ctx,
            action="team.create",
            resource_type="team",
            resource_id=spec.team_id,
            reason=f"Created team '{spec.name}'",
            metadata={"team_id": spec.team_id, "name": spec.name},
        )
        return spec

    @router.get(
        "/{team_id}",
        response_model=TeamDetailResponse,
        summary="Get team details and members",
    )
    def get_team(
        team_id: str,
        ctx: Annotated[AuthzContext, Depends(get_authz_context)],
        request: Request = cast("Request", None),
    ) -> TeamDetailResponse:
        if not (ctx.has_team_access(team_id) or "auditor" in ctx.roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied to team '{team_id}'.",
            )
        store = _get_team_store(request)
        team = store.get_team(team_id)
        if team is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Team '{team_id}' not found.",
            )
        members = store.list_team_members(team_id)
        return TeamDetailResponse(team=team, members=members)

    @router.delete(
        "/{team_id}",
        summary="Delete a team",
    )
    def delete_team(
        team_id: str,
        ctx: Annotated[AuthzContext, Depends(get_authz_context)],
        request: Request = cast("Request", None),
    ) -> dict[str, object]:
        _require_admin_or_operator(ctx)
        store = _get_team_store(request)
        deleted = bool(store.delete_team(team_id))
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Team '{team_id}' not found.",
            )
        _record_team_audit(
            store,
            ctx,
            action="team.delete",
            resource_type="team",
            resource_id=team_id,
            reason=f"Deleted team '{team_id}'",
            metadata={"team_id": team_id},
        )
        return {"team_id": team_id, "deleted": True}

    @router.put(
        "/{team_id}/members/{principal_id}",
        response_model=TeamMembership,
        summary="Add a member to a team or update their role",
    )
    def upsert_member(
        team_id: str,
        principal_id: str,
        body: TeamMemberUpsertRequest,
        ctx: Annotated[AuthzContext, Depends(get_authz_context)],
        request: Request = cast("Request", None),
    ) -> TeamMembership:
        if not ctx.is_team_lead(team_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Lead privileges on team '{team_id}' are required.",
            )
        store = _get_team_store(request)
        membership = TeamMembership(
            team_id=team_id,
            principal_id=principal_id,
            role=body.role,
            created_at=datetime.now(UTC).isoformat(),
        )
        try:
            store.upsert_team_membership(membership)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        _record_team_audit(
            store,
            ctx,
            action="team.member.upsert",
            resource_type="team_member",
            resource_id=f"{team_id}:{principal_id}",
            reason=f"Set role '{body.role}' for '{principal_id}' in team '{team_id}'",
            metadata={
                "team_id": team_id,
                "principal_id": principal_id,
                "role": str(body.role),
            },
        )
        return membership

    @router.delete(
        "/{team_id}/members/{principal_id}",
        summary="Remove a member from a team",
    )
    def remove_member(
        team_id: str,
        principal_id: str,
        ctx: Annotated[AuthzContext, Depends(get_authz_context)],
        request: Request = cast("Request", None),
    ) -> dict[str, object]:
        if not ctx.is_team_lead(team_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Lead privileges on team '{team_id}' are required.",
            )
        store = _get_team_store(request)
        removed = bool(store.remove_team_membership(team_id, principal_id))
        if not removed:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Member '{principal_id}' not found in team '{team_id}'.",
            )
        _record_team_audit(
            store,
            ctx,
            action="team.member.remove",
            resource_type="team_member",
            resource_id=f"{team_id}:{principal_id}",
            reason=f"Removed '{principal_id}' from team '{team_id}'",
            metadata={"team_id": team_id, "principal_id": principal_id},
        )
        return {"team_id": team_id, "principal_id": principal_id, "removed": True}

    return router


__all__ = [
    "create_teams_router",
    "TeamCreateRequest",
    "TeamDetailResponse",
    "TeamMemberUpsertRequest",
]
