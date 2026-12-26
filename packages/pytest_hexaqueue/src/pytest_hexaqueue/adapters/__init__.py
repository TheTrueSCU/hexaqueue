"""Adapter implementations for pytest-hexaqueue."""

from typing import TYPE_CHECKING, Any

from hexaqual.utils.lazy_exports import get_lazy_dir, resolve_lazy_export

if TYPE_CHECKING:
    from pytest_hexaqueue.adapters.archiver import create_workspace_archiver
    from pytest_hexaqueue.adapters.client import (
        HexaqueueTestDispatchClient,
        InMemoryTestDispatchClient,
    )
    from pytest_hexaqueue.adapters.generic_archiver import GenericWorkspaceArchiver
    from pytest_hexaqueue.adapters.git_archiver import GitWorkspaceArchiver
    from pytest_hexaqueue.adapters.local_runner import LocalSliceRunner
    from pytest_hexaqueue.adapters.slicer import (
        FileContiguousTestSlicer,
        RoundRobinTestSlicer,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str | None]] = {
    "create_workspace_archiver": (
        "pytest_hexaqueue.adapters.archiver",
        "create_workspace_archiver",
    ),
    "FileContiguousTestSlicer": (
        "pytest_hexaqueue.adapters.slicer",
        "FileContiguousTestSlicer",
    ),
    "GenericWorkspaceArchiver": (
        "pytest_hexaqueue.adapters.generic_archiver",
        "GenericWorkspaceArchiver",
    ),
    "GitWorkspaceArchiver": (
        "pytest_hexaqueue.adapters.git_archiver",
        "GitWorkspaceArchiver",
    ),
    "HexaqueueTestDispatchClient": (
        "pytest_hexaqueue.adapters.client",
        "HexaqueueTestDispatchClient",
    ),
    "InMemoryTestDispatchClient": (
        "pytest_hexaqueue.adapters.client",
        "InMemoryTestDispatchClient",
    ),
    "LocalSliceRunner": (
        "pytest_hexaqueue.adapters.local_runner",
        "LocalSliceRunner",
    ),
    "RoundRobinTestSlicer": (
        "pytest_hexaqueue.adapters.slicer",
        "RoundRobinTestSlicer",
    ),
}


def __dir__() -> list[str]:
    """Return module globals and lazily declared adapter exports.

    Returns:
        Sorted list of exposed attribute names.
    """
    return get_lazy_dir(_LAZY_EXPORTS, globals())


def __getattr__(name: str) -> Any:
    """Lazily resolve adapter re-exports on first access.

    Args:
        name: Requested attribute name.

    Returns:
        Resolved adapter symbol.

    Raises:
        AttributeError: If ``name`` is not a declared adapter export.
    """
    return resolve_lazy_export(name, _LAZY_EXPORTS, __name__, globals())


__all__ = [
    "create_workspace_archiver",
    "FileContiguousTestSlicer",
    "GenericWorkspaceArchiver",
    "GitWorkspaceArchiver",
    "HexaqueueTestDispatchClient",
    "InMemoryTestDispatchClient",
    "LocalSliceRunner",
    "RoundRobinTestSlicer",
]
