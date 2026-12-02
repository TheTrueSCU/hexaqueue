"""Unit tests for telemetry domain models in hexaqueue-core.

Notes/Architectural Intent:
    Tests GpuTelemetry and NodeTelemetryPulse instantiation, validation invariants,
    and computed utilization properties.
"""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from hexaqueue_core.domain.telemetry import GpuTelemetry, NodeTelemetryPulse


def test_gpu_telemetry_instantiation() -> None:
    """Verify GpuTelemetry creation and bounds."""
    gpu = GpuTelemetry(
        index=0,
        model="NVIDIA H100",
        power_w=350.0,
        temperature_c=65.0,
        utilization_pct=85.0,
        vram_total_mb=81920,
        vram_used_mb=40960,
    )
    assert gpu.index == 0
    assert gpu.utilization_pct == 85.0
    assert gpu.vram_used_mb == 40960


def test_node_telemetry_pulse_utilization_properties() -> None:
    """Verify NodeTelemetryPulse calculates memory and scratch utilization correctly."""
    now = datetime.now(UTC)
    pulse = NodeTelemetryPulse(
        worker_id="worker-node-1",
        timestamp=now,
        cpu_utilization_pct=50.0,
        load_average=(1.0, 0.8, 0.5),
        memory_used_mb=8192,
        memory_total_mb=16384,
        scratch_used_mb=1000,
        scratch_total_mb=4000,
        active_jobs=2,
    )
    assert pulse.worker_id == "worker-node-1"
    assert pulse.memory_utilization_pct == 50.0
    assert pulse.scratch_utilization_pct == 25.0


def test_node_telemetry_pulse_empty_worker_id() -> None:
    """Verify empty worker_id fails validation."""
    with pytest.raises(ValidationError):
        NodeTelemetryPulse(
            worker_id="   ",
            memory_used_mb=1024,
            memory_total_mb=2048,
            scratch_used_mb=100,
            scratch_total_mb=200,
        )


def test_format_scale_down_ttl_variants() -> None:
    """Verify format_scale_down_ttl for baseline, active, idle countdown, and imminent."""
    from datetime import UTC, datetime, timedelta

    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    baseline = NodeTelemetryPulse(
        worker_id="baseline-controller-01",
        memory_total_mb=4096,
        memory_used_mb=512,
        scratch_total_mb=10000,
        scratch_used_mb=100,
    )
    assert baseline.format_scale_down_ttl(now=now) == "Baseline (∞)"

    active_burst = NodeTelemetryPulse(
        worker_id="oci-worker-1",
        worker_kind="burst",
        active_jobs=1,
        idle_since=now - timedelta(minutes=2),
        scale_down_at=now + timedelta(minutes=3),
        memory_total_mb=4096,
        memory_used_mb=512,
        scratch_total_mb=10000,
        scratch_used_mb=100,
    )
    assert active_burst.format_scale_down_ttl(now=now) == "Active"

    idle_12m = NodeTelemetryPulse(
        worker_id="oci-worker-2",
        worker_kind="burst",
        active_jobs=0,
        idle_since=now - timedelta(minutes=2),
        scale_down_at=now + timedelta(minutes=12, seconds=30),
        memory_total_mb=4096,
        memory_used_mb=512,
        scratch_total_mb=10000,
        scratch_used_mb=100,
    )
    assert idle_12m.format_scale_down_ttl(now=now) == "12m 30s"

    idle_sub_min = NodeTelemetryPulse(
        worker_id="oci-worker-3",
        worker_kind="burst",
        active_jobs=0,
        scale_down_at=now + timedelta(seconds=45),
        memory_total_mb=4096,
        memory_used_mb=512,
        scratch_total_mb=10000,
        scratch_used_mb=100,
    )
    assert idle_sub_min.format_scale_down_ttl(now=now) == "<1m"

    idle_imminent = NodeTelemetryPulse(
        worker_id="oci-worker-4",
        worker_kind="burst",
        active_jobs=0,
        scale_down_at=now - timedelta(seconds=5),
        memory_total_mb=4096,
        memory_used_mb=512,
        scratch_total_mb=10000,
        scratch_used_mb=100,
    )
    assert idle_imminent.format_scale_down_ttl(now=now) == "Imminent"

    unconfigured = NodeTelemetryPulse(
        worker_id="oci-worker-5",
        worker_kind="burst",
        active_jobs=0,
        memory_total_mb=4096,
        memory_used_mb=512,
        scratch_total_mb=10000,
        scratch_used_mb=100,
    )
    assert unconfigured.format_scale_down_ttl(now=now) == "—"


__all__ = [
    "test_format_scale_down_ttl_variants",
    "test_gpu_telemetry_instantiation",
    "test_node_telemetry_pulse_empty_worker_id",
    "test_node_telemetry_pulse_utilization_properties",
]
