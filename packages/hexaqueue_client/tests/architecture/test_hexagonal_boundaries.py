"""Architecture boundary tests for hexaqueue_client."""

from __future__ import annotations

from pytest_archon import archrule


def test_domain_does_not_import_outer_layers() -> None:
    """Domain models must stay pure and never import ports or adapters."""
    (
        archrule("client_domain_pure")
        .match("hexaqueue_client.domain*")
        .should_not_import("hexaqueue_client.ports*", "hexaqueue_client.adapters*")
        .check("hexaqueue_client")
    )


def test_ports_do_not_import_adapters() -> None:
    """Ports must never depend on concrete adapters."""
    (
        archrule("client_ports_no_adapters")
        .match("hexaqueue_client.ports*")
        .should_not_import("hexaqueue_client.adapters*")
        .check("hexaqueue_client")
    )
