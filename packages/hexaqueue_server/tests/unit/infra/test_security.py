"""Unit tests for hexaqueue_server.infra.security.build_default_security_port."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from hexaqueue_core.adapters.security.noop import NoOpSecurityQuarantineAdapter
from hexaqueue_core.domain.collateral import CollateralBundle, CollateralState
from hexaqueue_scanner.adapters.composite import CompositeQuarantineScannerAdapter
from hexaqueue_server.infra.security import build_default_security_port


def test_default_security_port_is_composite_yara(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Default port uses CompositeQuarantineScannerAdapter backed by YARA-X/fallback."""
    monkeypatch.delenv("HEXAQUEUE_SECURITY_SCANNER", raising=False)
    monkeypatch.delenv("HEXAQUEUE_YARA_RULES_DIR", raising=False)

    port = build_default_security_port()
    assert isinstance(port, CompositeQuarantineScannerAdapter)

    clean_file = tmp_path / "clean.bin"
    clean_file.write_bytes(b"benign payload")
    bundle = CollateralBundle(
        id="col_clean",
        job_id="job_clean",
        filename="clean.bin",
        size_bytes=clean_file.stat().st_size,
        sha256_checksum="0" * 64,
        staging_uri=str(clean_file),
        state=CollateralState.SCANNING,
    )
    state, reason = asyncio.run(port.scan_collateral(bundle))
    assert state == CollateralState.APPROVED
    assert reason is None


def test_default_security_port_loads_rules_dir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Rules from HEXAQUEUE_YARA_RULES_DIR are compiled and quarantine matches."""
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "custom.yar").write_text(
        'rule CustomMalware { strings: $s = "BAD_SIGNATURE_XYZ" condition: $s }',
        encoding="utf-8",
    )
    monkeypatch.delenv("HEXAQUEUE_SECURITY_SCANNER", raising=False)
    monkeypatch.setenv("HEXAQUEUE_YARA_RULES_DIR", str(rules_dir))

    port = build_default_security_port()
    assert isinstance(port, CompositeQuarantineScannerAdapter)

    bad_file = tmp_path / "bad.bin"
    bad_file.write_bytes(b"prefix BAD_SIGNATURE_XYZ suffix")
    bundle = CollateralBundle(
        id="col_bad",
        job_id="job_bad",
        filename="bad.bin",
        size_bytes=bad_file.stat().st_size,
        sha256_checksum="1" * 64,
        staging_uri=str(bad_file),
        state=CollateralState.SCANNING,
    )
    state, reason = asyncio.run(port.scan_collateral(bundle))
    assert state == CollateralState.QUARANTINED
    assert reason is not None


def test_default_security_port_noop_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HEXAQUEUE_SECURITY_SCANNER=noop explicitly disables scanning."""
    monkeypatch.setenv("HEXAQUEUE_SECURITY_SCANNER", "noop")
    port = build_default_security_port()
    assert isinstance(port, NoOpSecurityQuarantineAdapter)
