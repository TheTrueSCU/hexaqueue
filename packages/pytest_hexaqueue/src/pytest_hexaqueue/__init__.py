"""pytest-hexaqueue - Distributed Test Slicing, Remote Execution, and Multi-CSP Free-Tier Runner Plugin."""

from typing import TYPE_CHECKING, Any

from hexaqual.utils.lazy_exports import get_lazy_dir, resolve_lazy_export

if TYPE_CHECKING:
    from pytest_hexaqueue import adapters, domain, infra, ports
    from pytest_hexaqueue.adapters.client import (
        HexaqueueTestDispatchClient,
        InMemoryTestDispatchClient,
    )
    from pytest_hexaqueue.adapters.local_runner import LocalSliceRunner
    from pytest_hexaqueue.adapters.slicer import (
        FileContiguousTestSlicer,
        RoundRobinTestSlicer,
    )
    from pytest_hexaqueue.domain.delta import WorkspaceDeltaBundle
    from pytest_hexaqueue.domain.outcome import SliceOutcomeReport, TestOutcomeItem
    from pytest_hexaqueue.domain.slice import (
        TestItemInfo,
        TestRunSession,
        TestSliceSpec,
    )
    from pytest_hexaqueue.ports.client import HexaqueueTestDispatchPort
    from pytest_hexaqueue.ports.slicer import TestSlicerPort

_LAZY_EXPORTS: dict[str, tuple[str, str | None]] = {
    "adapters": ("pytest_hexaqueue.adapters", None),
    "domain": ("pytest_hexaqueue.domain", None),
    "FileContiguousTestSlicer": (
        "pytest_hexaqueue.adapters.slicer",
        "FileContiguousTestSlicer",
    ),
    "HexaqueueTestDispatchClient": (
        "pytest_hexaqueue.adapters.client",
        "HexaqueueTestDispatchClient",
    ),
    "HexaqueueTestDispatchPort": (
        "pytest_hexaqueue.ports.client",
        "HexaqueueTestDispatchPort",
    ),
    "infra": ("pytest_hexaqueue.infra", None),
    "InMemoryTestDispatchClient": (
        "pytest_hexaqueue.adapters.client",
        "InMemoryTestDispatchClient",
    ),
    "LocalSliceRunner": (
        "pytest_hexaqueue.adapters.local_runner",
        "LocalSliceRunner",
    ),
    "ports": ("pytest_hexaqueue.ports", None),
    "RoundRobinTestSlicer": (
        "pytest_hexaqueue.adapters.slicer",
        "RoundRobinTestSlicer",
    ),
    "SliceOutcomeReport": (
        "pytest_hexaqueue.domain.outcome",
        "SliceOutcomeReport",
    ),
    "TestItemInfo": ("pytest_hexaqueue.domain.slice", "TestItemInfo"),
    "TestOutcomeItem": ("pytest_hexaqueue.domain.outcome", "TestOutcomeItem"),
    "TestRunSession": ("pytest_hexaqueue.domain.slice", "TestRunSession"),
    "TestSlicerPort": ("pytest_hexaqueue.ports.slicer", "TestSlicerPort"),
    "TestSliceSpec": ("pytest_hexaqueue.domain.slice", "TestSliceSpec"),
    "WorkspaceDeltaBundle": (
        "pytest_hexaqueue.domain.delta",
        "WorkspaceDeltaBundle",
    ),
}


def __dir__() -> list[str]:
    """Return module globals and lazily declared public exports.

    Returns:
        Sorted list of exposed attribute names.
    """
    return get_lazy_dir(_LAZY_EXPORTS, globals())


def __getattr__(name: str) -> Any:
    """Lazily resolve top-level package re-exports on first access.

    Args:
        name: Requested attribute name.

    Returns:
        Resolved submodule or exported symbol.

    Raises:
        AttributeError: If ``name`` is not a declared package export.
    """
    return resolve_lazy_export(name, _LAZY_EXPORTS, __name__, globals())


__all__ = [
    "adapters",
    "domain",
    "FileContiguousTestSlicer",
    "HexaqueueTestDispatchClient",
    "HexaqueueTestDispatchPort",
    "infra",
    "InMemoryTestDispatchClient",
    "LocalSliceRunner",
    "ports",
    "RoundRobinTestSlicer",
    "SliceOutcomeReport",
    "TestItemInfo",
    "TestOutcomeItem",
    "TestRunSession",
    "TestSlicerPort",
    "TestSliceSpec",
    "WorkspaceDeltaBundle",
]
