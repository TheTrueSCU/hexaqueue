"""Unified RBAC, ReBAC (OpenFGA), and Policy-as-Code (OPA) evaluation engine.

Notes/Architectural Intent:
    Implements ``hexastack_auth.ports.policy.AuthorizationPolicyPort`` for
    Hexaqueue. Combines deterministic bitmask/permission evaluation
    (``AuthzContext``) with optional externalized OPA (``OpaPolicyAdapter``)
    and OpenFGA (``OpenFgaPolicyAdapter``) engines configured via environment
    variables, plus scoped bot token queue/template/concurrency enforcement.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from hexastack_auth.adapters.opa.policy import OpaPolicyAdapter
from hexastack_auth.adapters.openfga.policy import OpenFgaPolicyAdapter
from hexastack_auth.domain.models import Identity
from hexastack_auth.ports.policy import AuthorizationPolicyPort

from hexaqueue_core.domain.rbac import (
    AuthzContext,
    Permission,
    Role,
    compile_role_mask,
    effective_permissions_for_mask,
    normalize_permission,
)


def identity_to_authz_context(
    identity: Identity, *, active_role: str | None = None
) -> AuthzContext:
    """Convert a ``hexastack_auth.Identity`` into a compiled ``AuthzContext``.

    Args:
        identity: Authenticated ``Identity`` from ``hexastack-auth``.
        active_role: Optional UI/CLI step-down role filter.

    Returns:
        Frozen ``AuthzContext`` with bitmask roles and effective permissions.
    """
    claims = identity.claims or {}
    raw_project_ids = claims.get("project_ids", ())
    if isinstance(raw_project_ids, str):
        project_ids: tuple[str, ...] = (raw_project_ids,)
    elif isinstance(raw_project_ids, (list, tuple, set, frozenset)):
        project_ids = tuple(str(p) for p in raw_project_ids)
    else:
        project_ids = ()
    allowed_queues = claims.get("allowed_queues")
    allowed_templates = claims.get("allowed_templates")
    max_conc = claims.get("max_concurrency")

    ctx = AuthzContext.from_roles(
        identity.user_id,
        identity.roles,
        explicit_permissions=identity.permissions,
        project_ids=project_ids,
        tenant_id=identity.tenant_id,
        active_role=active_role,
    )
    if (
        claims.get("token_id") is not None
        or allowed_queues is not None
        or allowed_templates is not None
        or max_conc is not None
    ):
        return ctx.model_copy(
            update={
                "token_id": claims.get("token_id"),
                "allowed_queues": (
                    frozenset(str(q) for q in allowed_queues)
                    if isinstance(allowed_queues, (list, tuple, set, frozenset))
                    else None
                ),
                "allowed_templates": (
                    frozenset(str(t) for t in allowed_templates)
                    if isinstance(allowed_templates, (list, tuple, set, frozenset))
                    else None
                ),
                "max_concurrency": (
                    int(max_conc)
                    if isinstance(max_conc, (int, float, str))
                    and not isinstance(max_conc, bool)
                    else None
                ),
            }
        )
    return ctx


class HexaqueuePolicyEngine(AuthorizationPolicyPort):
    """Composable authorization engine uniting RBAC bitmasks, OPA, and OpenFGA."""

    def __init__(
        self,
        *,
        opa_adapter: AuthorizationPolicyPort | None = None,
        openfga_adapter: AuthorizationPolicyPort | None = None,
        opa_guarded_actions: frozenset[str] = frozenset(
            {
                Permission.NODES_SSH,
                Permission.NODES_DRAIN,
                Permission.COLLATERAL_PROMOTE,
                Permission.CLUSTER_CIRCUIT_BREAKER_WRITE,
                Permission.CLUSTER_POOL_CEILING_WRITE,
            }
        ),
    ) -> None:
        """Initialize the policy engine with optional external adapters.

        Args:
            opa_adapter: Optional ``OpaPolicyAdapter`` for Rego policy guardrails.
            openfga_adapter: Optional ``OpenFgaPolicyAdapter`` for ReBAC tuples.
            opa_guarded_actions: Actions that consult OPA when ``opa_adapter`` is set.
        """
        self._opa = opa_adapter
        self._openfga = openfga_adapter
        self._opa_guarded_actions = opa_guarded_actions

    def is_authorized(
        self,
        identity: Identity,
        action: str,
        resource: str,
        *,
        context: Mapping[str, Any] | None = None,
    ) -> bool:
        """Evaluate authorization for a ``hexastack_auth.Identity``."""
        ctx = identity_to_authz_context(identity)
        return self.evaluate(ctx, action, resource=resource, context=context)

    def evaluate(
        self,
        ctx: AuthzContext,
        action: str,
        *,
        resource: str = "cluster",
        resource_owner: str | None = None,
        resource_project: str | None = None,
        context: Mapping[str, Any] | None = None,
    ) -> bool:
        """Evaluate an ``AuthzContext`` against RBAC, bot constraints, OPA, and OpenFGA.

        Args:
            ctx: Resolved ``AuthzContext``.
            action: Required dot-notation permission (e.g. ``'jobs.cancel'`` or ``'nodes.ssh'``).
            resource: Logical resource identifier (e.g. ``'job:j-1'``).
            resource_owner: Optional owner principal ID for ``.own`` scope checks.
            resource_project: Optional project/tenant ID for ``.project`` scope checks.
            context: Optional request attributes (e.g. ``queue``, ``template``, ``active_jobs``).

        Returns:
            True if authorized, False otherwise.
        """
        req_ctx = dict(context or {})
        if not self._check_bot_token_constraints(ctx, req_ctx):
            return False

        norm_action = normalize_permission(action)
        allowed = self._check_rbac_and_scope(
            ctx,
            norm_action,
            resource_owner=resource_owner,
            resource_project=resource_project,
        )
        if not allowed and self._openfga is not None:
            ident = self._to_identity(ctx)
            allowed = self._openfga.is_authorized(
                ident, norm_action, resource, context=req_ctx
            )
        if not allowed:
            return False

        if self._opa is not None and norm_action in self._opa_guarded_actions:
            ident = self._to_identity(ctx)
            return self._opa.is_authorized(
                ident, norm_action, resource, context=req_ctx
            )
        return True

    def _check_bot_token_constraints(
        self, ctx: AuthzContext, req_ctx: Mapping[str, Any]
    ) -> bool:
        if ctx.allowed_queues:
            target_queue = req_ctx.get("queue")
            if target_queue and str(target_queue) not in ctx.allowed_queues:
                return False
        if ctx.allowed_templates:
            target_tpl = req_ctx.get("template")
            if target_tpl and str(target_tpl) not in ctx.allowed_templates:
                return False
        if ctx.max_concurrency is not None:
            active_jobs = req_ctx.get("active_jobs")
            if active_jobs is not None and int(active_jobs) >= ctx.max_concurrency:
                return False
        return True

    def _check_rbac_and_scope(
        self,
        ctx: AuthzContext,
        norm_action: str,
        *,
        resource_owner: str | None,
        resource_project: str | None,
    ) -> bool:
        if "*" in ctx.permissions:
            return True
        if ctx.has_permission(norm_action) or ctx.has_permission(f"{norm_action}.any"):
            return True
        if (
            resource_project is not None
            and resource_project in ctx.project_ids
            and ctx.has_permission(f"{norm_action}.project")
        ):
            return True
        return bool(
            resource_owner is not None
            and resource_owner == ctx.principal_id
            and ctx.has_permission(f"{norm_action}.own")
        )

    @staticmethod
    def _to_identity(ctx: AuthzContext) -> Identity:
        return Identity(
            user_id=ctx.principal_id,
            roles=ctx.roles,
            permissions=ctx.permissions,
            tenant_id=ctx.tenant_id,
            claims={
                "role_mask": ctx.role_mask,
                "project_ids": sorted(ctx.project_ids),
            },
            is_authenticated=ctx.principal_id != "anonymous",
        )


def create_policy_engine_from_env() -> HexaqueuePolicyEngine:
    """Construct ``HexaqueuePolicyEngine`` from ``HEXAQUEUE_OPA_*`` and ``HEXAQUEUE_OPENFGA_*``."""
    opa_url = os.environ.get("HEXAQUEUE_OPA_URL", "").strip()
    opa_path = os.environ.get(
        "HEXAQUEUE_OPA_POLICY_PATH", "v1/data/hexaqueue/authz/allow"
    ).strip()
    opa = (
        OpaPolicyAdapter(base_url=opa_url, default_policy_path=opa_path)
        if opa_url
        else None
    )

    fga_url = os.environ.get("HEXAQUEUE_OPENFGA_URL", "").strip()
    fga_store = os.environ.get("HEXAQUEUE_OPENFGA_STORE_ID", "").strip()
    fga_model = os.environ.get("HEXAQUEUE_OPENFGA_MODEL_ID", "").strip() or None
    openfga = (
        OpenFgaPolicyAdapter(api_url=fga_url, store_id=fga_store, model_id=fga_model)
        if fga_url and fga_store
        else None
    )
    return HexaqueuePolicyEngine(opa_adapter=opa, openfga_adapter=openfga)


__all__ = [
    "compile_role_mask",
    "create_policy_engine_from_env",
    "effective_permissions_for_mask",
    "HexaqueuePolicyEngine",
    "identity_to_authz_context",
    "Role",
]
