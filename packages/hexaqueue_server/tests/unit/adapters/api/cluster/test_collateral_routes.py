"""Unit tests for collateral routes registration."""

from fastapi import APIRouter

from hexaqueue_server.adapters.api.cluster.collateral_routes import (
    register_collateral_routes,
)


def test_register_collateral_routes_smoke() -> None:
    """Verify register_collateral_routes adds routes."""
    router = APIRouter()
    register_collateral_routes(router)
    assert len(router.routes) > 0
