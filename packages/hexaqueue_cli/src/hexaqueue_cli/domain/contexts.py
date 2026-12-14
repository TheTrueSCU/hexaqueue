"""Domain models and path resolution for multi-cluster CLI contexts.

Notes/Architectural Intent:
    Represents named Hexaqueue cluster endpoints and per-context user
    credentials (wrapped in ``SecretStr``) persisted on developer workstations.
    Pure domain models with zero network or filesystem side effects.
"""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class ClusterContext(BaseModel):
    """Named remote Hexaqueue cluster connection and identity profile."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description="Unique context identifier")
    controller_url: str = Field(
        min_length=1, description="Base URL of the remote hexaqueue-server controller"
    )
    user_id: str = Field(
        default="default",
        min_length=1,
        description="Authenticated Hexaqueue principal ID for this cluster",
    )
    auth_type: str = Field(
        default="token",
        description="Authentication mechanism ('token', 'oidc', or 'none')",
    )
    token: SecretStr | None = Field(
        default=None,
        description="Optional bearer/admin token wrapped in SecretStr",
    )
    dashboard_url: str | None = Field(
        default=None,
        description="Optional companion dashboard base URL",
    )

    @field_validator("name", "user_id", mode="before")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = str(value).strip()
        if not cleaned:
            msg = "Value cannot be empty or whitespace"
            raise ValueError(msg)
        return cleaned

    @field_validator("controller_url", "dashboard_url", mode="before")
    @classmethod
    def _normalize_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip().rstrip("/")
        return cleaned or None


class ContextsConfig(BaseModel):
    """Collection of named cluster contexts and the active selection."""

    model_config = ConfigDict(extra="forbid")

    active_context: str | None = Field(
        default=None,
        description="Name of the currently active cluster context, or None for local mode",
    )
    contexts: dict[str, ClusterContext] = Field(
        default_factory=dict,
        description="Mapping of context name to ClusterContext profile",
    )

    def get_active(self) -> ClusterContext | None:
        """Return the active ClusterContext if set and present, otherwise None."""
        if not self.active_context:
            return None
        return self.contexts.get(self.active_context)


def resolve_contexts_path() -> Path:
    """Resolve the workstation contexts TOML file path.

    Returns:
        Path to ``contexts.toml`` honoring ``HEXAQUEUE_CONTEXTS_FILE`` and
        ``XDG_CONFIG_HOME`` before defaulting to ``~/.config/hexaqueue/contexts.toml``.
    """
    override = os.environ.get("HEXAQUEUE_CONTEXTS_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base_dir = Path(xdg_config).expanduser() if xdg_config else Path.home() / ".config"
    return base_dir / "hexaqueue" / "contexts.toml"


__all__ = [
    "ClusterContext",
    "ContextsConfig",
    "resolve_contexts_path",
]
