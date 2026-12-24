"""Property-based invariant fuzzing tests for hexaqueue_scanner domain models.

Notes/Architectural Intent:
    Verifies connection target validation, metrics arithmetic invariants, JSON
    round-trip stability, and immutability across randomized inputs for scanner
    configurations, reports, metrics, and security lifecycle events.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from hexaqueue_core.domain.collateral import CollateralState
from hexaqueue_scanner.domain.config import (
    ClamAvConfig,
    CloudDeferenceConfig,
    ScannerConfig,
    YaraRuleConfig,
)
from hexaqueue_scanner.domain.events import (
    CollateralApprovedEvent,
    CollateralQuarantinedEvent,
    CollateralRejectedEvent,
    SecurityScanCompletedEvent,
)
from hexaqueue_scanner.domain.models import CompositeScanReport, ScannerMetrics

_NON_EMPTY_TEXT = st.text(min_size=1, max_size=64)
_AWARE_UTC_DATETIMES = st.datetimes(
    min_value=datetime(2000, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.just(UTC),
)


@given(
    socket_path=st.one_of(st.none(), _NON_EMPTY_TEXT),
    host=st.one_of(st.none(), _NON_EMPTY_TEXT),
    port=st.one_of(st.none(), st.integers(min_value=1, max_value=65535)),
    chunk_size_bytes=st.integers(min_value=1024, max_value=16 * 1024 * 1024),
    max_stream_bytes=st.integers(min_value=1024, max_value=1024 * 1024 * 1024),
    timeout_seconds=st.floats(
        min_value=0.001, max_value=3600.0, allow_nan=False, allow_infinity=False
    ),
)
def test_clamav_config_target_validation_and_round_trip(
    socket_path: str | None,
    host: str | None,
    port: int | None,
    chunk_size_bytes: int,
    max_stream_bytes: int,
    timeout_seconds: float,
) -> None:
    """ClamAvConfig requires socket_path or host and round-trips cleanly via JSON."""
    if not socket_path and not host:
        with pytest.raises(ValidationError):
            ClamAvConfig(
                socket_path=socket_path,
                host=host,
                port=port,
                chunk_size_bytes=chunk_size_bytes,
                max_stream_bytes=max_stream_bytes,
                timeout_seconds=timeout_seconds,
            )
        return

    cfg = ClamAvConfig(
        socket_path=socket_path,
        host=host,
        port=port,
        chunk_size_bytes=chunk_size_bytes,
        max_stream_bytes=max_stream_bytes,
        timeout_seconds=timeout_seconds,
    )
    restored = ClamAvConfig.model_validate_json(cfg.model_dump_json())
    assert restored == cfg


@given(
    inline_rules=st.lists(st.text(max_size=64), max_size=4),
    rule_paths=st.lists(st.text(max_size=64), max_size=4),
    timeout_seconds=st.floats(
        min_value=0.001, max_value=3600.0, allow_nan=False, allow_infinity=False
    ),
    aws_guardduty_enabled=st.booleans(),
    azure_defender_enabled=st.booleans(),
    quarantine_on_threat=st.booleans(),
)
def test_scanner_config_json_round_trip(
    inline_rules: list[str],
    rule_paths: list[str],
    timeout_seconds: float,
    aws_guardduty_enabled: bool,
    azure_defender_enabled: bool,
    quarantine_on_threat: bool,
) -> None:
    """ScannerConfig round-trips losslessly with arbitrary rule and deference options."""
    cfg = ScannerConfig(
        yara=YaraRuleConfig(
            inline_rules=inline_rules,
            rule_paths=rule_paths,
            timeout_seconds=timeout_seconds,
        ),
        cloud=CloudDeferenceConfig(
            aws_guardduty_enabled=aws_guardduty_enabled,
            azure_defender_enabled=azure_defender_enabled,
        ),
        quarantine_on_threat=quarantine_on_threat,
    )
    restored = ScannerConfig.model_validate_json(cfg.model_dump_json())
    assert restored == cfg


@given(
    total_scans=st.integers(min_value=0, max_value=10**6),
    approved_scans=st.integers(min_value=0, max_value=10**6),
    quarantined_scans=st.integers(min_value=0, max_value=10**6),
    rejected_scans=st.integers(min_value=0, max_value=10**6),
    error_scans=st.integers(min_value=0, max_value=10**6),
    total_duration_seconds=st.floats(
        min_value=0.0, max_value=10**7, allow_nan=False, allow_infinity=False
    ),
)
def test_scanner_metrics_average_duration_invariant(
    total_scans: int,
    approved_scans: int,
    quarantined_scans: int,
    rejected_scans: int,
    error_scans: int,
    total_duration_seconds: float,
) -> None:
    """ScannerMetrics.average_duration_seconds is finite, non-negative, and exact."""
    metrics = ScannerMetrics(
        total_scans=total_scans,
        approved_scans=approved_scans,
        quarantined_scans=quarantined_scans,
        rejected_scans=rejected_scans,
        error_scans=error_scans,
        total_duration_seconds=total_duration_seconds,
    )
    avg = metrics.average_duration_seconds
    assert math.isfinite(avg)
    assert avg >= 0.0
    if total_scans == 0:
        assert avg == 0.0
    else:
        assert math.isclose(avg, total_duration_seconds / total_scans, rel_tol=1e-12)


@given(
    collateral_id=_NON_EMPTY_TEXT,
    duration_seconds=st.floats(
        min_value=0.0, max_value=86_400.0, allow_nan=False, allow_infinity=False
    ),
    is_clean=st.booleans(),
    quarantine_reason=st.one_of(st.none(), st.text(max_size=64)),
    scanned_at=_AWARE_UTC_DATETIMES,
)
def test_composite_scan_report_json_round_trip(
    collateral_id: str,
    duration_seconds: float,
    is_clean: bool,
    quarantine_reason: str | None,
    scanned_at: datetime,
) -> None:
    """CompositeScanReport is immutable and round-trips cleanly through JSON."""
    report = CompositeScanReport(
        collateral_id=collateral_id,
        duration_seconds=duration_seconds,
        is_clean=is_clean,
        quarantine_reason=quarantine_reason,
        scanned_at=scanned_at,
    )
    restored = CompositeScanReport.model_validate_json(report.model_dump_json())
    assert restored == report
    with pytest.raises(ValidationError):
        report.is_clean = not is_clean  # ty: ignore[invalid-assignment]


@given(
    collateral_id=_NON_EMPTY_TEXT,
    duration_seconds=st.floats(
        min_value=0.0, max_value=86_400.0, allow_nan=False, allow_infinity=False
    ),
    is_clean=st.booleans(),
    state=st.sampled_from(list(CollateralState)),
    timestamp=_AWARE_UTC_DATETIMES,
    uri=_NON_EMPTY_TEXT,
    checksum=_NON_EMPTY_TEXT,
    engine=_NON_EMPTY_TEXT,
    reason=_NON_EMPTY_TEXT,
)
def test_scanner_events_json_round_trip(
    collateral_id: str,
    duration_seconds: float,
    is_clean: bool,
    state: CollateralState,
    timestamp: datetime,
    uri: str,
    checksum: str,
    engine: str,
    reason: str,
) -> None:
    """All scanner lifecycle events round-trip losslessly through JSON."""
    completed = SecurityScanCompletedEvent(
        collateral_id=collateral_id,
        duration_seconds=duration_seconds,
        is_clean=is_clean,
        state=state,
        timestamp=timestamp,
    )
    assert (
        SecurityScanCompletedEvent.model_validate_json(completed.model_dump_json())
        == completed
    )

    approved = CollateralApprovedEvent(
        collateral_id=collateral_id,
        active_uri=uri,
        duration_seconds=duration_seconds,
        sha256_checksum=checksum,
        timestamp=timestamp,
    )
    assert (
        CollateralApprovedEvent.model_validate_json(approved.model_dump_json())
        == approved
    )

    quarantined = CollateralQuarantinedEvent(
        collateral_id=collateral_id,
        quarantine_uri=uri,
        scanner_engine=engine,
        threat_name=reason,
        timestamp=timestamp,
    )
    assert (
        CollateralQuarantinedEvent.model_validate_json(quarantined.model_dump_json())
        == quarantined
    )

    rejected = CollateralRejectedEvent(
        collateral_id=collateral_id,
        reason=reason,
        timestamp=timestamp,
    )
    assert (
        CollateralRejectedEvent.model_validate_json(rejected.model_dump_json())
        == rejected
    )
