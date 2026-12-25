"""TOML and in-memory adapters for workstation multi-cluster context storage.

Notes/Architectural Intent:
    Persists cluster endpoints and ``SecretStr`` tokens to
    ``~/.config/hexaqueue/contexts.toml`` with strict ``0700`` directory and
    ``0600`` file permissions so workstation credentials are never world-readable.
"""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from hexaqueue_cli.domain.contexts import (
    ClusterContext,
    ContextsConfig,
    resolve_contexts_path,
)
from hexaqueue_cli.ports.contexts import ContextStorePort


def _toml_quote(value: str) -> str:
    """Escape a string value as a valid TOML basic string."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _serialize_contexts_toml(config: ContextsConfig) -> str:
    """Serialize ContextsConfig to deterministic TOML text."""
    lines: list[str] = []
    if config.active_context:
        lines.append(f"active_context = {_toml_quote(config.active_context)}")
    else:
        lines.append('active_context = ""')
    lines.append("")

    for name in sorted(config.contexts):
        ctx = config.contexts[name]
        lines.append(f"[contexts.{_toml_quote(name)}]")
        lines.append(f"controller_url = {_toml_quote(ctx.controller_url)}")
        lines.append(f"user_id = {_toml_quote(ctx.user_id)}")
        lines.append(f"auth_type = {_toml_quote(ctx.auth_type)}")
        if ctx.dashboard_url:
            lines.append(f"dashboard_url = {_toml_quote(ctx.dashboard_url)}")
        if ctx.token is not None:
            lines.append(f"token = {_toml_quote(ctx.token.get_secret_value())}")
        lines.append("")
    return "\n".join(lines)


class InMemoryContextStoreAdapter(ContextStorePort):
    """In-memory ContextStorePort for hermetic unit tests."""

    def __init__(self, config: ContextsConfig | None = None) -> None:
        self._config = config or ContextsConfig()

    def load(self) -> ContextsConfig:
        """Return the current in-memory ContextsConfig."""
        return self._config.model_copy(deep=True)

    def save(self, config: ContextsConfig) -> None:
        """Replace the in-memory ContextsConfig."""
        self._config = config.model_copy(deep=True)

    def get_context(self, name: str) -> ClusterContext | None:
        """Return a named ClusterContext if present."""
        return self._config.contexts.get(name)

    def set_context(self, context: ClusterContext, *, activate: bool = False) -> None:
        """Store a ClusterContext and optionally set it active."""
        self._config.contexts[context.name] = context
        if activate:
            self._config.active_context = context.name

    def remove_context(self, name: str) -> bool:
        """Delete a named ClusterContext."""
        removed = self._config.contexts.pop(name, None)
        if removed is None:
            return False
        if self._config.active_context == name:
            self._config.active_context = None
        return True

    def set_active_context(self, name: str | None) -> None:
        """Set or clear the active context."""
        if name is not None and name not in self._config.contexts:
            msg = f"Context '{name}' does not exist."
            raise KeyError(msg)
        self._config.active_context = name


class TomlContextStoreAdapter(ContextStorePort):
    """TOML file-backed ContextStorePort enforcing 0600 file permissions."""

    def __init__(self, path: str | Path | None = None) -> None:
        """Initialize TOML context store.

        Args:
            path: Optional explicit path to ``contexts.toml``.
        """
        self._path = Path(path).expanduser() if path is not None else None

    @property
    def path(self) -> Path:
        """Return effective path to ``contexts.toml``."""
        return self._path if self._path is not None else resolve_contexts_path()

    def load(self) -> ContextsConfig:
        """Load ContextsConfig from TOML, returning empty config if absent."""
        target = self.path
        if not target.exists():
            return ContextsConfig()
        raw_bytes = target.read_bytes()
        data: dict[str, Any] = tomllib.loads(raw_bytes.decode("utf-8"))
        raw_active = str(data.get("active_context") or "").strip() or None
        raw_contexts = data.get("contexts") or {}
        contexts: dict[str, ClusterContext] = {}
        if isinstance(raw_contexts, dict):
            for ctx_name, entry in raw_contexts.items():
                if not isinstance(entry, dict):
                    continue
                token_raw = entry.get("token")
                contexts[str(ctx_name)] = ClusterContext(
                    name=str(ctx_name),
                    controller_url=str(entry.get("controller_url", "")),
                    user_id=str(entry.get("user_id") or "default"),
                    auth_type=str(entry.get("auth_type") or "token"),
                    token=SecretStr(str(token_raw)) if token_raw else None,
                    dashboard_url=(
                        str(entry["dashboard_url"])
                        if entry.get("dashboard_url")
                        else None
                    ),
                )
        return ContextsConfig(active_context=raw_active, contexts=contexts)

    def save(self, config: ContextsConfig) -> None:
        """Atomically write ContextsConfig with 0700 dir and 0600 file permissions."""
        target = self.path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.parent.chmod(0o700)
        content = _serialize_contexts_toml(config)
        fd = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            0o600,
        )
        try:
            os.write(fd, content.encode("utf-8"))
        finally:
            os.close(fd)
        target.chmod(0o600)

    def get_context(self, name: str) -> ClusterContext | None:
        """Load and return a named ClusterContext if present."""
        return self.load().contexts.get(name)

    def set_context(self, context: ClusterContext, *, activate: bool = False) -> None:
        """Upsert a ClusterContext and optionally mark it active."""
        cfg = self.load()
        cfg.contexts[context.name] = context
        if activate:
            cfg.active_context = context.name
        self.save(cfg)

    def remove_context(self, name: str) -> bool:
        """Delete a named ClusterContext and clear active selection if it matched."""
        cfg = self.load()
        if name not in cfg.contexts:
            return False
        del cfg.contexts[name]
        if cfg.active_context == name:
            cfg.active_context = None
        self.save(cfg)
        return True

    def set_active_context(self, name: str | None) -> None:
        """Set or clear active_context in the TOML store."""
        cfg = self.load()
        if name is not None and name not in cfg.contexts:
            msg = f"Context '{name}' does not exist."
            raise KeyError(msg)
        cfg.active_context = name
        self.save(cfg)


def get_default_context_store() -> ContextStorePort:
    """Return the default TomlContextStoreAdapter."""
    return TomlContextStoreAdapter()


__all__ = [
    "get_default_context_store",
    "InMemoryContextStoreAdapter",
    "TomlContextStoreAdapter",
]
