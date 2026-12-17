"""Shared test doubles for SliceLeaseCoordinator unit tests."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hexaqueue_core.domain.collateral import CollateralState


class FakeCollateralService:
    """In-memory collateral service stub for lease coordinator tests."""

    def __init__(self) -> None:
        self.states: dict[str, CollateralState] = {
            "col-shared": CollateralState.SCANNING,
        }

    async def get_bundle(self, collateral_id: str) -> SimpleNamespace:
        return SimpleNamespace(id=collateral_id, state=self.states[collateral_id])

    async def get_download_url(self, collateral_id: str) -> str:
        return f"https://cas.example/{collateral_id}"


@pytest.fixture
def fake_collateral_service() -> FakeCollateralService:
    """Return a fresh FakeCollateralService instance."""
    return FakeCollateralService()
