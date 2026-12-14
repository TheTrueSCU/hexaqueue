"""Unit tests for HexaqueuePolicyEngine (RBAC, bot constraints, OPA/OpenFGA)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_auth.ports.policy import AuthorizationPolicyPort

from hexaqueue_core.domain.rbac import AuthzContext, Permission
from hexaqueue_server.adapters.security.policy import (
    HexaqueuePolicyEngine,
    identity_to_authz_context,
)


class _StubPolicyAdapter(AuthorizationPolicyPort):
    def __init__(self, decision: bool) -> None:
        self.decision = decision
        self.calls: list[tuple[str, str, str]] = []

    def is_authorized(
        self,
        identity: Identity,
        action: str,
        resource: str,
        *,
        context: Mapping[str, Any] | None = None,
    ) -> bool:
        self.calls.append((identity.user_id, action, resource))
        return self.decision


def test_bot_token_constraints_enforced() -> None:
    """Verify scoped bot tokens cannot exceed queue, template, or concurrency bounds."""
    ctx = AuthzContext(
        principal_id="ci-bot",
        roles=frozenset({"bot"}),
        role_mask=0,
        permissions=frozenset({Permission.RUNS_SUBMIT}),
        token_id="tok-1",
        allowed_queues=frozenset({"gpu-a10"}),
        allowed_templates=frozenset({"pytest-unit"}),
        max_concurrency=2,
    )
    engine = HexaqueuePolicyEngine()
    assert engine.evaluate(
        ctx,
        Permission.RUNS_SUBMIT,
        context={"queue": "gpu-a10", "template": "pytest-unit", "active_jobs": 1},
    )
    assert not engine.evaluate(
        ctx,
        Permission.RUNS_SUBMIT,
        context={"queue": "gpu-h100", "template": "pytest-unit", "active_jobs": 1},
    )
    assert not engine.evaluate(
        ctx,
        Permission.RUNS_SUBMIT,
        context={"queue": "gpu-a10", "template": "untrusted", "active_jobs": 1},
    )
    assert not engine.evaluate(
        ctx,
        Permission.RUNS_SUBMIT,
        context={"queue": "gpu-a10", "template": "pytest-unit", "active_jobs": 2},
    )


def test_opa_guardrail_can_deny_even_when_rbac_allows() -> None:
    """Verify OPA adapter acts as a fail-closed guardrail on privileged actions."""
    opa = _StubPolicyAdapter(decision=False)
    engine = HexaqueuePolicyEngine(opa_adapter=opa)
    admin_ctx = AuthzContext.from_roles("rjdw", ["admin"])
    assert not engine.evaluate(admin_ctx, Permission.NODES_SSH, resource="node:n-1")
    assert len(opa.calls) == 1


def test_openfga_rebac_fallback_grants_scoped_access() -> None:
    """Verify OpenFGA adapter can grant resource-scoped access."""
    fga = _StubPolicyAdapter(decision=True)
    engine = HexaqueuePolicyEngine(openfga_adapter=fga)
    ident = Identity(user_id="bob", roles=frozenset({"viewer"}))
    ctx = identity_to_authz_context(ident)
    assert engine.evaluate(ctx, Permission.LOGS_READ_PROJECT, resource="run:r-42")
    assert len(fga.calls) == 1
