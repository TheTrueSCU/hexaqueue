"""Unit tests for atomic CAS file promotion and sidecar metadata helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hexaqueue_collateral.adapters.cas_files import (
    atomic_promote_file,
    coerce_kind_tier_ttl,
    parse_iso_dt,
    read_cas_sidecar,
    sidecar_path,
    write_cas_sidecar,
)
from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralKind,
    CollateralState,
    CollateralTier,
)


def test_atomic_promote_file_copies_and_skips_existing(tmp_path: Path) -> None:
    staged = tmp_path / "staged.tar.gz"
    staged.write_bytes(b"payload-v1")
    active = tmp_path / "active" / "abc" / "bundle.tar.gz"

    atomic_promote_file(staged, active)
    assert active.read_bytes() == b"payload-v1"
    assert not list(active.parent.glob("*.tmp"))

    staged.write_bytes(b"payload-v2")
    atomic_promote_file(staged, active)
    assert active.read_bytes() == b"payload-v1"


def test_atomic_promote_file_cleans_up_temp_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged = tmp_path / "staged.tar.gz"
    staged.write_bytes(b"payload")
    active = tmp_path / "active" / "abc" / "bundle.tar.gz"

    def _boom(_src: Path, dst: Path) -> None:
        dst.write_bytes(b"partial")
        msg = "interrupted copy"
        raise RuntimeError(msg)

    monkeypatch.setattr("hexaqueue_collateral.adapters.cas_files.shutil.copy2", _boom)

    with pytest.raises(RuntimeError, match="interrupted copy"):
        atomic_promote_file(staged, active)

    assert not active.exists()
    assert not list(active.parent.glob("*.tmp"))


def test_sidecar_round_trip_and_invalid_json(tmp_path: Path) -> None:
    active = tmp_path / "bundle.tar.gz"
    active.write_bytes(b"data")
    bundle = CollateralBundle(
        id="col-1",
        job_id="job-1",
        owner="alice",
        filename="bundle.tar.gz",
        size_bytes=4,
        sha256_checksum="a" * 64,
        kind=CollateralKind.BUNDLE,
        tier=CollateralTier.TEMPORARY,
        state=CollateralState.APPROVED,
        staging_uri=str(active),
        active_uri=str(active),
        ttl_seconds=3600,
    )

    write_cas_sidecar(bundle)
    meta = read_cas_sidecar(active)
    assert meta["id"] == "col-1"
    assert meta["owner"] == "alice"

    sidecar_path(active).write_text("{bad json", encoding="utf-8")
    assert read_cas_sidecar(active) == {}


def test_parse_iso_dt_and_coerce_kind_tier_ttl() -> None:
    fallback = datetime(2026, 1, 1, tzinfo=UTC)
    assert parse_iso_dt("2026-06-01T12:00:00Z", fallback) == datetime(
        2026, 6, 1, 12, 0, tzinfo=UTC
    )
    assert parse_iso_dt("not-a-date", fallback) == fallback

    kind, tier, ttl = coerce_kind_tier_ttl(
        {"kind": "invalid", "tier": "invalid", "ttl_seconds": -5}
    )
    assert kind == CollateralKind.BUNDLE
    assert tier == CollateralTier.TEMPORARY
    assert ttl is None
