"""Domain models for worker and node hardware telemetry pulses.

Notes/Architectural Intent:
    Defines foundational immutable data structures representing point-in-time
    hardware resource utilization (CPU, memory, disk, NVML/GPU) and compute worker status.
    Enables cluster-wide observability across monitor daemons, scheduler controllers, and clients.
"""

from datetime import UTC, datetime, timedelta
from typing import Literal, Self

from hexastack_core.domain import Generic
from pydantic import BaseModel, ConfigDict, Field, model_validator


class GpuTelemetry(BaseModel):
    """Point-in-time telemetry metrics for a GPU accelerator.

    Args:
        index: Zero-indexed GPU device index.
        model: Hardware device name (e.g. 'NVIDIA A100-SXM4-80GB').
        utilization_pct: GPU compute utilization percentage (0.0 to 100.0).
        vram_used_mb: VRAM memory used in megabytes.
        vram_total_mb: Total VRAM memory available in megabytes.
        temperature_c: GPU core temperature in Celsius.
        power_w: Current power draw in Watts.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    index: int = Field(ge=0, description="Device index")
    model: str = Field(description="GPU hardware model identifier")
    power_w: float = Field(
        default=0.0, ge=0.0, description="Power consumption in Watts"
    )
    temperature_c: float = Field(default=0.0, description="Core temperature in Celsius")
    utilization_pct: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="Compute utilization percentage",
    )
    vram_total_mb: int = Field(ge=0, description="Total VRAM in MB")
    vram_used_mb: int = Field(default=0, ge=0, description="Used VRAM in MB")


class NodeTelemetryPulse(Generic):
    """Periodic hardware telemetry pulse emitted by a worker compute node.

    Args:
        worker_id: Unique worker node identifier.
        timestamp: Pulse emission timestamp in UTC.
        cpu_utilization_pct: CPU core utilization percentage (0.0 to 100.0).
        load_average: 1-minute, 5-minute, and 15-minute system load averages.
        memory_used_mb: System RAM currently utilized in MB.
        memory_total_mb: Total system RAM in MB.
        scratch_used_mb: Scratch disk volume space consumed in MB.
        scratch_total_mb: Total scratch disk volume space in MB.
        active_jobs: Count of concurrently executing jobs on this worker.
        gpu_metrics: List of GpuTelemetry instances for attached accelerators.
        worker_kind: Provisioning classification ('baseline' or 'burst').
        idle_since: UTC timestamp when worker became idle (None if busy or unknown).
        scale_down_at: UTC timestamp when idle burst worker is eligible for scale-down.
        idle_ttl_seconds: Configured pool warm-idle TTL in seconds before scale-down.
        heartbeat_ttl_seconds: Seconds remaining before stale-worker heartbeat cutoff.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    active_jobs: int = Field(default=0, ge=0, description="Active running jobs count")
    cpu_utilization_pct: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="CPU utilization percentage",
    )
    gpu_metrics: list[GpuTelemetry] = Field(
        default_factory=list, description="Attached GPU accelerator telemetry"
    )
    heartbeat_ttl_seconds: float | None = Field(
        default=None,
        ge=0.0,
        description="Seconds remaining before stale-worker heartbeat cutoff",
    )
    idle_since: datetime | None = Field(
        default=None,
        description="UTC timestamp when worker became idle",
    )
    idle_ttl_seconds: int | None = Field(
        default=None,
        ge=0,
        description="Configured pool warm-idle TTL in seconds",
    )
    labels: dict[str, str] = Field(
        default_factory=dict,
        description="Worker capability and pool labels copied from registration",
    )
    load_average: tuple[float, float, float] = Field(
        default=(0.0, 0.0, 0.0), description="Load averages (1m, 5m, 15m)"
    )
    memory_total_mb: int = Field(gt=0, description="Total physical RAM in MB")
    memory_used_mb: int = Field(ge=0, description="Used physical RAM in MB")
    owner_id: str | None = Field(
        default=None,
        description="Owning principal ID for PERSONAL/TEAM workstation workers",
    )
    scale_down_at: datetime | None = Field(
        default=None,
        description="UTC timestamp when idle burst worker is eligible for scale-down",
    )
    scratch_total_mb: int = Field(gt=0, description="Total scratch disk capacity in MB")
    scratch_used_mb: int = Field(ge=0, description="Used scratch disk space in MB")
    team_id: str | None = Field(
        default=None,
        description="Optional team/project scope for TEAM workstation workers",
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Pulse emission timestamp",
    )
    trust_tier: str | None = Field(
        default=None,
        description="Node scheduling trust boundary (PERSONAL, TEAM, SHARED)",
    )
    worker_id: str = Field(description="Unique worker node identifier")
    worker_kind: Literal["baseline", "burst"] | None = Field(
        default=None,
        description="Worker provisioning classification ('baseline' or 'burst')",
    )

    @property
    def memory_utilization_pct(self) -> float:
        """Percentage of RAM utilized."""
        return round((self.memory_used_mb / self.memory_total_mb) * 100.0, 2)

    @property
    def scratch_utilization_pct(self) -> float:
        """Percentage of scratch disk utilized."""
        return round((self.scratch_used_mb / self.scratch_total_mb) * 100.0, 2)

    def format_scale_down_ttl(self, now: datetime | None = None) -> str:
        """Format human-readable burst-worker idle scale-down TTL label.

        Args:
            now: Optional UTC timestamp override for deterministic formatting.

        Returns:
            ``"Baseline (∞)"`` for baseline workers, ``"Active"`` when running jobs,
            countdown string (e.g. ``"12m 30s"``, ``"<1m"``, ``"Imminent"``) for idle
            burst workers, or ``"—"`` when no idle TTL is configured.
        """
        lowered = self.worker_id.lower()
        is_baseline = self.worker_kind == "baseline" or (
            self.worker_kind is None
            and (lowered.startswith("baseline-") or "-baseline-" in lowered)
        )
        if is_baseline:
            return "Baseline (∞)"
        if self.active_jobs > 0:
            return "Active"
        target = self.scale_down_at
        if (
            target is None
            and self.idle_since is not None
            and self.idle_ttl_seconds is not None
        ):
            target = self.idle_since + timedelta(seconds=self.idle_ttl_seconds)
        if target is None:
            return "—"
        current = now or datetime.now(UTC)
        remaining = (target - current).total_seconds()
        if remaining <= 0:
            return "Imminent"
        if remaining < 60:
            return "<1m"
        mins = int(remaining // 60)
        secs = int(remaining % 60)
        return f"{mins}m {secs}s"

    @model_validator(mode="after")
    def validate_invariants(self) -> Self:
        """Validate invariant constraints."""
        if not self.worker_id.strip():
            msg = "worker_id cannot be empty"
            raise ValueError(msg)
        return self


__all__ = [
    "GpuTelemetry",
    "NodeTelemetryPulse",
]
