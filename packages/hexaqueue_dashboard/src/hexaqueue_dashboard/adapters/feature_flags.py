"""OpenFeature capability & UI feature-flag adapter via ``hexastack-flags``.

Notes/Architectural Intent:
    Gates Dashboard UI capabilities (browser xterm terminal, collateral
    promotion, experimental executors, native CSP toggle, role-view switcher,
    bot token management) dynamically without redeploying, backed by
    ``hexastack_flags.adapters.openfeature.OpenFeatureFlagAdapter`` and
    ``HEXAQUEUE_FLAG_*`` environment overrides.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from hexastack_core.domain.feature_flags import EvaluationContext
from hexastack_flags.adapters.openfeature import OpenFeatureFlagAdapter

from hexaqueue_core.domain.rbac import AuthzContext

DEFAULT_FLAG_VALUES: dict[str, bool] = {
    "ui.xterm_terminal": True,
    "ui.collateral_promotion": True,
    "ui.experimental_executors": False,
    "ui.csp_native_toggle": True,
    "ui.role_switcher": True,
    "ui.bot_token_management": True,
}


class HexaqueueFeatureFlags:
    """Evaluates UI and capability feature flags using OpenFeature."""

    def __init__(
        self,
        adapter: OpenFeatureFlagAdapter | None = None,
        *,
        overrides: Mapping[str, bool] | None = None,
    ) -> None:
        """Initialize the feature flag evaluator.

        Args:
            adapter: Optional ``OpenFeatureFlagAdapter`` instance.
            overrides: Optional explicit boolean overrides (e.g. for tests).
        """
        self._adapter = adapter or OpenFeatureFlagAdapter()
        self._overrides = dict(overrides or {})

    def is_enabled(
        self,
        flag_key: str,
        ctx: AuthzContext | None = None,
        *,
        default: bool | None = None,
    ) -> bool:
        """Evaluate a boolean capability flag for the given authorization context.

        Args:
            flag_key: Canonical flag key (e.g. ``'ui.xterm_terminal'``).
            ctx: Optional ``AuthzContext`` for targeting key and role attributes.
            default: Fallback default if not specified in ``DEFAULT_FLAG_VALUES``.

        Returns:
            Boolean evaluation result.
        """
        if flag_key in self._overrides:
            return self._overrides[flag_key]

        env_key = f"HEXAQUEUE_FLAG_{flag_key.upper().replace('.', '_')}"
        env_val = os.environ.get(env_key)
        if env_val is not None:
            return env_val.strip().lower() in {"1", "true", "yes", "on"}

        fallback = (
            default if default is not None else DEFAULT_FLAG_VALUES.get(flag_key, False)
        )
        attributes: dict[str, object] = {}
        targeting_key: str | None = None
        if ctx is not None:
            targeting_key = ctx.principal_id
            attributes["roles"] = sorted(ctx.roles)
            attributes["role_mask"] = ctx.role_mask
            if ctx.tenant_id is not None:
                attributes["tenant_id"] = ctx.tenant_id

        eval_ctx = (
            EvaluationContext(targeting_key=targeting_key, attributes=attributes)
            if targeting_key is not None or attributes
            else None
        )
        return bool(
            self._adapter.get_boolean_value(
                flag_key,
                default=fallback,
                context=eval_ctx,
            )
        )


__all__ = [
    "DEFAULT_FLAG_VALUES",
    "HexaqueueFeatureFlags",
]
