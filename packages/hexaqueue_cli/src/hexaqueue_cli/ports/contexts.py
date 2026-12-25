"""Port interface for workstation multi-cluster context persistence.

Notes/Architectural Intent:
    Decouples CLI commands (``hq context``, ``hq auth``) and session resolution
    from the underlying storage mechanism (0600 TOML file, OS keyring, or
    in-memory test double).
"""

from abc import ABC, abstractmethod

from hexastack_core.ports.composite import single_adapter_only

from hexaqueue_cli.domain.contexts import ClusterContext, ContextsConfig


@single_adapter_only
class ContextStorePort(ABC):
    """Abstract port for loading and saving workstation cluster contexts."""

    @abstractmethod
    def load(self) -> ContextsConfig:
        """Load the current ContextsConfig from storage.

        Returns:
            ContextsConfig instance (empty if no config file exists yet).
        """

    @abstractmethod
    def save(self, config: ContextsConfig) -> None:
        """Persist the full ContextsConfig with restricted permissions.

        Args:
            config: ContextsConfig to persist.
        """

    @abstractmethod
    def get_context(self, name: str) -> ClusterContext | None:
        """Retrieve a single ClusterContext by name, or None if absent."""

    @abstractmethod
    def set_context(self, context: ClusterContext, *, activate: bool = False) -> None:
        """Insert or update a named ClusterContext and optionally activate it.

        Args:
            context: ClusterContext to store.
            activate: When True, set ``active_context`` to ``context.name``.
        """

    @abstractmethod
    def remove_context(self, name: str) -> bool:
        """Remove a named ClusterContext.

        Args:
            name: Context identifier to delete.

        Returns:
            True if the context existed and was removed, False otherwise.
        """

    @abstractmethod
    def set_active_context(self, name: str | None) -> None:
        """Select the active cluster context, or clear it when ``name`` is None.

        Args:
            name: Context name to activate, or None to return to local mode.

        Raises:
            KeyError: If ``name`` is non-None and does not exist in stored contexts.
        """


__all__ = [
    "ContextStorePort",
]
