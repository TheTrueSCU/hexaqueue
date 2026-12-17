"""Unit tests for federated node discovery."""

from hexaqueue_cli.adapters.local.federation import list_federated_nodes


def test_list_federated_nodes_callable() -> None:
    """Verify list_federated_nodes is importable and callable."""
    assert callable(list_federated_nodes)
