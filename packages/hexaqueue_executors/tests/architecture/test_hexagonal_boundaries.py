"""Architecture boundary tests for hexaqueue_executors."""

from __future__ import annotations

from pytest_archon import archrule


def test_domain_does_not_import_outer_layers() -> None:
    """Domain models must stay pure and never import ports or adapters."""
    (
        archrule("executors_domain_pure")
        .match("hexaqueue_executors.domain*")
        .should_not_import(
            "hexaqueue_executors.ports*", "hexaqueue_executors.adapters*"
        )
        .check("hexaqueue_executors")
    )


def test_ports_do_not_import_adapters() -> None:
    """Ports must never depend on concrete adapters."""
    (
        archrule("executors_ports_no_adapters")
        .match("hexaqueue_executors.ports*")
        .should_not_import("hexaqueue_executors.adapters*")
        .check("hexaqueue_executors")
    )
