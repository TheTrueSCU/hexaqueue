"""pytest-hexaqueue - Distributed Test Slicing, Remote Execution, and Multi-CSP Free-Tier Runner Plugin."""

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
from pytest_hexaqueue.domain.slice import TestItemInfo, TestRunSession, TestSliceSpec
from pytest_hexaqueue.ports.client import HexaqueueTestDispatchPort
from pytest_hexaqueue.ports.slicer import TestSlicerPort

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
