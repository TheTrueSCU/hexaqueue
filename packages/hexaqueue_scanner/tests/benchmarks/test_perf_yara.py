"""Performance microbenchmarks for YARA-X and heuristic collateral scanning.

Notes/Architectural Intent:
    Measures single-file scan latency for ``YaraRuleScannerAdapter`` across clean
    and threat-bearing payloads as well as ``CompositeQuarantineScannerAdapter``
    orchestration overhead.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from hexaqueue_core.domain.collateral import CollateralBundle, CollateralState
from hexaqueue_scanner.adapters.composite import CompositeQuarantineScannerAdapter
from hexaqueue_scanner.adapters.yara import YaraRuleScannerAdapter
from hexaqueue_scanner.domain.config import YaraRuleConfig

if TYPE_CHECKING:
    from pytest_benchmark.fixture import BenchmarkFixture

_SAMPLE_RULE = 'rule BenchThreat { strings: $s = "BENCH_MALWARE_SIG" condition: $s }'


def test_perf_yara_scan_clean_64kb(benchmark: BenchmarkFixture, tmp_path: Path) -> None:
    """Benchmark scanning a clean 64 KB binary artifact."""
    artifact = tmp_path / "clean_64k.bin"
    artifact.write_bytes(b"A" * 65_536)
    adapter = YaraRuleScannerAdapter(config=YaraRuleConfig(inline_rules=[_SAMPLE_RULE]))

    def _run() -> bool:
        result = asyncio.run(adapter.scan_file(artifact))
        return result.is_clean

    is_clean = benchmark(_run)
    assert is_clean is True


def test_perf_yara_scan_threat_64kb(
    benchmark: BenchmarkFixture, tmp_path: Path
) -> None:
    """Benchmark detecting a threat signature near the tail of a 64 KB artifact."""
    artifact = tmp_path / "threat_64k.bin"
    artifact.write_bytes(b"A" * 65_000 + b"BENCH_MALWARE_SIG" + b"B" * 100)
    adapter = YaraRuleScannerAdapter(config=YaraRuleConfig(inline_rules=[_SAMPLE_RULE]))

    def _run() -> bool:
        result = asyncio.run(adapter.scan_file(artifact))
        return result.is_clean

    is_clean = benchmark(_run)
    assert is_clean is False


def test_perf_composite_quarantine_scan(
    benchmark: BenchmarkFixture, tmp_path: Path
) -> None:
    """Benchmark CompositeQuarantineScannerAdapter wrapping YaraRuleScannerAdapter."""
    artifact = tmp_path / "bundle.tar.gz"
    artifact.write_bytes(b"safe-payload-" * 512)
    bundle = CollateralBundle(
        id="col_bench_001",
        job_id="job_bench_001",
        filename="bundle.tar.gz",
        size_bytes=artifact.stat().st_size,
        sha256_checksum="0" * 64,
        staging_uri=str(artifact),
        state=CollateralState.SCANNING,
    )
    scanner = CompositeQuarantineScannerAdapter(
        engines=[
            YaraRuleScannerAdapter(config=YaraRuleConfig(inline_rules=[_SAMPLE_RULE]))
        ]
    )

    def _run() -> CollateralState:
        state, _reason = asyncio.run(scanner.scan_collateral(bundle))
        return state

    final_state = benchmark(_run)
    assert final_state == CollateralState.APPROVED
