"""Unit tests for _CollateralCqrsMixin."""

from collections.abc import Generator
from contextlib import contextmanager
from unittest.mock import AsyncMock

import pytest

from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralKind,
    CollateralTier,
)
from hexaqueue_core.domain.cqrs import ListCollateralQuery
from hexaqueue_server.infra.cqrs.cluster.collateral import _CollateralCqrsMixin


def test_collateral_cqrs_mixin_exposes_handlers() -> None:
    """Verify _CollateralCqrsMixin exposes collateral handlers."""
    assert hasattr(_CollateralCqrsMixin, "handle_register_collateral")
    assert hasattr(_CollateralCqrsMixin, "handle_list_collateral")


@pytest.mark.asyncio
async def test_handle_list_collateral_propagates_acting_as() -> None:
    """Verify handle_list_collateral forwards user_id and elevate via acting_as."""
    observed: list[tuple[str, bool]] = []
    bundle_rjdw = CollateralBundle(
        id="col-1",
        job_id="j-1",
        filename="wheel.whl",
        kind=CollateralKind.BUNDLE,
        owner="rjdw",
        sha256_checksum="a" * 64,
        size_bytes=1024,
        tier=CollateralTier.TEMPORARY,
        staging_uri="file:///tmp/wheel.whl",
    )

    class _FakeCollateralService(_CollateralCqrsMixin):
        def __init__(self) -> None:
            self.collateral_service = self
            self.controller = None

        @contextmanager
        def acting_as(self, user_id: str, elevate: bool) -> Generator[None]:
            observed.append((user_id, elevate))
            yield

        list_bundles = AsyncMock(return_value=[bundle_rjdw])

    svc = _FakeCollateralService()
    res_user = await svc.handle_list_collateral(
        ListCollateralQuery(user_id="rjdw", elevate=False)
    )
    res_admin = await svc.handle_list_collateral(
        ListCollateralQuery(user_id="rjdw", elevate=True)
    )

    assert [b.id for b in res_user] == ["col-1"]
    assert [b.id for b in res_admin] == ["col-1"]
    assert observed == [("rjdw", False), ("rjdw", True)]
