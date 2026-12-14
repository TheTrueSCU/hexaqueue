"""Unit tests for ContextStorePort abstract contract."""

from hexaqueue_cli.adapters.context_store import InMemoryContextStoreAdapter
from hexaqueue_cli.domain.contexts import ClusterContext
from hexaqueue_cli.ports.contexts import ContextStorePort


def test_context_store_port_contract() -> None:
    """Verify ContextStorePort lifecycle via InMemoryContextStoreAdapter."""
    store: ContextStorePort = InMemoryContextStoreAdapter()
    ctx = ClusterContext(
        name="dev", controller_url="http://127.0.0.1:8000", user_id="rjdw"
    )
    store.set_context(ctx, activate=True)

    loaded = store.load()
    assert loaded.active_context == "dev"
    fetched = store.get_context("dev")
    assert fetched is not None
    assert fetched.user_id == "rjdw"

    removed = store.remove_context("dev")
    assert removed is True
    assert store.load().active_context is None
