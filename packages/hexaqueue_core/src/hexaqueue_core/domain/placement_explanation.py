"""Job placement explanation value objects and reason-code rendering.

Notes/Architectural Intent:
    Answers "where did my job run, or where will it run, and why?" using
    normalized labels by default so submitters never see raw CSP identifiers
    (OCIDs, instance IDs, subnets, or availability domains) unless the viewer
    holds ``csp.inspect_native`` permission.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class PlacementReasonCode(StrEnum):
    """Normalized reason codes describing job placement or pending wait state.

    Notes/Architectural Intent:
        Produced once on the server and rendered identically across Dashboard,
        CLI, and MCP surfaces. Unknown codes degrade to ``UNKNOWN``.
    """

    BASELINE_AVAILABLE = "baseline_available"
    CAPABILITY_MATCH = "capability_match"
    CIRCUIT_OPEN_FALLBACK = "circuit_open_fallback"
    POOL_PROVISIONING = "pool_provisioning"
    PREEMPTIBLE_ALLOWED = "preemptible_allowed"
    PRIMARY_CAPACITY_EXHAUSTED = "primary_capacity_exhausted"
    SPILLOVER_QUEUE_WAIT_EXCEEDED = "spillover_queue_wait_exceeded"
    UNKNOWN = "unknown"
    WAITING_FOR_CAPABILITY = "waiting_for_capability"
    WAITING_FOR_CAPACITY = "waiting_for_capacity"
    WAITING_FOR_FAIRSHARE = "waiting_for_fairshare"
    WARM_CACHE_AFFINITY = "warm_cache_affinity"


_REASON_TEMPLATES: dict[PlacementReasonCode, str] = {
    PlacementReasonCode.BASELINE_AVAILABLE: "Ran on baseline pool with available capacity.",
    PlacementReasonCode.CAPABILITY_MATCH: "Matched required capability tag.",
    PlacementReasonCode.CIRCUIT_OPEN_FALLBACK: "Routed to fallback pool because primary pool circuit breaker is open.",
    PlacementReasonCode.POOL_PROVISIONING: "Waiting for target worker pool to finish provisioning.",
    PlacementReasonCode.PREEMPTIBLE_ALLOWED: "Scheduled on preemptible burst capacity as permitted by job policy.",
    PlacementReasonCode.PRIMARY_CAPACITY_EXHAUSTED: "Spilled over to burst pool because primary pool capacity was exhausted.",
    PlacementReasonCode.SPILLOVER_QUEUE_WAIT_EXCEEDED: "Ran on burst pool because baseline queue wait threshold was exceeded.",
    PlacementReasonCode.UNKNOWN: "Placement reason is unavailable.",
    PlacementReasonCode.WAITING_FOR_CAPABILITY: "Waiting for a worker node matching required capability tags.",
    PlacementReasonCode.WAITING_FOR_CAPACITY: "Waiting for available compute capacity.",
    PlacementReasonCode.WAITING_FOR_FAIRSHARE: "Waiting due to fair-share queue priority ordering.",
    PlacementReasonCode.WARM_CACHE_AFFINITY: "Placed on worker with warm collateral cache affinity.",
}


def coerce_placement_reason_code(
    raw: str | PlacementReasonCode | None,
) -> PlacementReasonCode:
    """Safely coerce a raw string into a ``PlacementReasonCode``.

    Args:
        raw: Raw reason code string, enum member, or ``None``.

    Returns:
        Matching ``PlacementReasonCode``, degrading to ``UNKNOWN`` if unrecognized.
    """
    if isinstance(raw, PlacementReasonCode):
        return raw
    if not raw:
        return PlacementReasonCode.UNKNOWN
    try:
        return PlacementReasonCode(raw.strip().lower())
    except ValueError:
        return PlacementReasonCode.UNKNOWN


def render_placement_reason(
    code: str | PlacementReasonCode | None,
    detail: str | None = None,
) -> str:
    """Render a normalized human-readable explanation for a placement reason code.

    Args:
        code: Placement reason code enum or raw string.
        detail: Optional non-sensitive supplemental context (e.g., ``"gpu:a100"``).

    Returns:
        Plain-text explanation suitable for Dashboard, CLI, and API responses.
    """
    resolved = coerce_placement_reason_code(code)
    base = _REASON_TEMPLATES.get(
        resolved, _REASON_TEMPLATES[PlacementReasonCode.UNKNOWN]
    )
    cleaned = (detail or "").strip()
    if not cleaned:
        return base
    return f"{base} ({cleaned})"


class NativePlacementDetail(BaseModel):
    """Privileged CSP-native placement metadata guarded by ``csp.inspect_native``.

    Notes/Architectural Intent:
        Only attached to ``JobPlacementExplanation.native_detail`` when the
        caller holds native cloud inspection privileges.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    availability_domain: str | None = Field(
        default=None, description="Cloud availability domain or zone"
    )
    instance_id: str | None = Field(
        default=None, description="Native cloud instance identifier or OCID"
    )
    provider: str | None = Field(
        default=None, description="Cloud service provider identifier (e.g. oci, gcp)"
    )
    region: str | None = Field(default=None, description="Cloud region identifier")
    subnet_id: str | None = Field(
        default=None, description="Native VPC/subnet identifier"
    )


class JobPlacementExplanation(BaseModel):
    """Normalized submitter-facing explanation of where a job ran (or waits) and why.

    Notes/Architectural Intent:
        ``native_detail`` is strictly ``None`` for non-privileged audiences so
        no raw CSP identifiers leak across API, CLI, or Dashboard projections.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    explanation: str = Field(description="Plain-text placement or wait explanation")
    is_pending: bool = Field(
        default=False, description="True if job is still queued awaiting placement"
    )
    job_id: str = Field(description="Target job identifier")
    native_detail: NativePlacementDetail | None = Field(
        default=None,
        description="Privileged CSP-native metadata (omitted for normalized views)",
    )
    pool_label: str = Field(
        default="baseline",
        description="Normalized pool label (e.g. baseline, burst, personal, team)",
    )
    preemptible: bool = Field(
        default=False, description="Whether the placed worker is preemptible"
    )
    queue_tier: str = Field(default="default", description="Normalized queue tier name")
    reason_code: PlacementReasonCode = Field(
        default=PlacementReasonCode.UNKNOWN,
        description="Enumerated placement reason code",
    )
    resource_profile: str = Field(
        default="x86", description="Normalized resource profile label"
    )


def build_placement_explanation(
    *,
    job_id: str,
    reason_code: str | PlacementReasonCode | None,
    pool_label: str = "baseline",
    resource_profile: str = "x86",
    queue_tier: str = "default",
    preemptible: bool = False,
    is_pending: bool = False,
    detail: str | None = None,
    native_detail: NativePlacementDetail | None = None,
    include_native: bool = False,
) -> JobPlacementExplanation:
    """Construct a normalized ``JobPlacementExplanation`` DTO.

    Args:
        job_id: Target job identifier.
        reason_code: Placement or wait reason code (unknown values degrade safely).
        pool_label: Normalized pool label (never an OCID or instance ID).
        resource_profile: Normalized compute profile (e.g. ``x86``, ``arm64``, ``gpu:a100``).
        queue_tier: Queue tier name.
        preemptible: Whether execution used preemptible capacity.
        is_pending: True when the job is still queued.
        detail: Optional non-sensitive detail suffix appended to explanation text.
        native_detail: Optional CSP-native placement metadata.
        include_native: Whether the viewer holds ``csp.inspect_native`` permission.

    Returns:
        Frozen ``JobPlacementExplanation`` with ``native_detail`` stripped unless
        ``include_native=True``.
    """
    resolved_code = coerce_placement_reason_code(reason_code)
    return JobPlacementExplanation(
        job_id=job_id,
        pool_label=pool_label,
        resource_profile=resource_profile,
        queue_tier=queue_tier,
        preemptible=preemptible,
        is_pending=is_pending,
        reason_code=resolved_code,
        explanation=render_placement_reason(resolved_code, detail=detail),
        native_detail=native_detail if include_native else None,
    )


__all__ = [
    "build_placement_explanation",
    "coerce_placement_reason_code",
    "JobPlacementExplanation",
    "NativePlacementDetail",
    "PlacementReasonCode",
    "render_placement_reason",
]
