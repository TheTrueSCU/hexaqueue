"""Collateral and artifact lifecycle domain models.

Notes/Architectural Intent:
    Defines the states, kinds, retention tiers, and invariant models for job
    collateral bundles. Collateral flows through an isolated direct-to-object-store
    quarantine pipeline before promotion to clean active compute storage.
"""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Self

from hexastack_core.domain import Generic
from pydantic import BaseModel, ConfigDict, Field, model_validator

from hexaqueue_core.domain.settings import SettingSource, SettingsPrecedenceMode


class CollateralState(StrEnum):
    r"""Lifecycle states for uploaded job collateral bundles.

    State Progression:
        REGISTERED -> UPLOADED -> SCANNING -> APPROVED -> [Clean Active Storage]
                                           \-> QUARANTINED (Threat detected / isolated)
                                           \-> REJECTED (Policy/MIME/Checksum violation)
    """

    REGISTERED = "REGISTERED"
    UPLOADED = "UPLOADED"
    SCANNING = "SCANNING"
    APPROVED = "APPROVED"
    QUARANTINED = "QUARANTINED"
    REJECTED = "REJECTED"


class CollateralTier(StrEnum):
    """Retention tier for collateral in Content-Addressable Storage (CAS).

    Tiers:
        PERMANENT: Golden images, prod base environments, and datasets exempt from GC.
        TEMPORARY: Ephemeral development binaries and PR builds subject to LRU eviction.
    """

    PERMANENT = "PERMANENT"
    TEMPORARY = "TEMPORARY"


class CollateralKind(StrEnum):
    """Categorical classification of the collateral payload."""

    BUNDLE = "BUNDLE"
    CONTAINER_IMAGE = "CONTAINER_IMAGE"
    DATASET = "DATASET"
    INFRA_PLAN = "INFRA_PLAN"
    OS_IMAGE = "OS_IMAGE"
    TEST_BINARY = "TEST_BINARY"


VALID_COLLATERAL_TRANSITIONS: dict[CollateralState, set[CollateralState]] = {
    CollateralState.REGISTERED: {CollateralState.UPLOADED, CollateralState.REJECTED},
    CollateralState.UPLOADED: {CollateralState.SCANNING, CollateralState.REJECTED},
    CollateralState.SCANNING: {
        CollateralState.APPROVED,
        CollateralState.QUARANTINED,
        CollateralState.REJECTED,
    },
    CollateralState.APPROVED: set(),
    CollateralState.QUARANTINED: set(),
    CollateralState.REJECTED: set(),
}


def can_transition_collateral(
    from_state: CollateralState, to_state: CollateralState
) -> bool:
    """Verify if a collateral state transition is legally permissible.

    Args:
        from_state: Current state of the collateral bundle.
        to_state: Target transition state.

    Returns:
        True if the transition is allowed by the lifecycle state machine, False otherwise.
    """
    if from_state == to_state:
        return True
    return to_state in VALID_COLLATERAL_TRANSITIONS.get(from_state, set())


class CollateralBundle(Generic):
    """Domain model representing a job collateral bundle in CAS.

    Args:
        id: Unique collateral bundle identifier (e.g. 'col_84920').
        job_id: Associated job identifier.
        filename: Original submitted filename.
        size_bytes: Size in bytes of the collateral.
        sha256_checksum: Hex-encoded expected SHA-256 checksum digest.
        kind: Categorical classification (OS_IMAGE, CONTAINER_IMAGE, etc.).
        tier: Retention tier (PERMANENT vs TEMPORARY).
        state: Current collateral lifecycle state.
        staging_uri: Isolated quarantine/staging object storage URI.
        active_uri: Verified clean storage URI (set only upon APPROVED state).
        quarantine_reason: Reason if QUARANTINED or REJECTED.
        active_pin_count: Number of running jobs actively referencing this bundle.
        ttl_seconds: Optional custom time-to-live in seconds for TEMPORARY collateral.
        created_at: Creation timestamp in UTC.
        updated_at: Last state update timestamp in UTC.

    Raises:
        ValueError: If active_uri is set prior to APPROVED state or if state
            invariants are violated.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(description="Unique collateral identifier")
    job_id: str = Field(description="Associated job ID")
    owner: str = Field(default="default", description="Owner identity")
    filename: str = Field(description="Original filename")
    size_bytes: int = Field(ge=0, description="Size in bytes")
    sha256_checksum: str = Field(
        min_length=64, max_length=64, description="Hex SHA-256 digest"
    )
    kind: CollateralKind = Field(
        default=CollateralKind.BUNDLE, description="Classification kind"
    )
    tier: CollateralTier = Field(
        default=CollateralTier.TEMPORARY, description="Retention tier"
    )
    state: CollateralState = Field(
        default=CollateralState.REGISTERED, description="Lifecycle state"
    )
    staging_uri: str = Field(description="Quarantine / staging URI")
    active_uri: str | None = Field(default=None, description="Clean active storage URI")
    quarantine_reason: str | None = Field(
        default=None, description="Reason if quarantined or rejected"
    )
    active_pin_count: int = Field(
        default=0, ge=0, description="Active job pin reference count"
    )
    ttl_seconds: int | None = Field(
        default=None,
        ge=1,
        description="Optional custom time-to-live in seconds for TEMPORARY collateral",
    )
    last_accessed_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Last accessed or pinned timestamp in UTC",
    )
    access_count: int = Field(default=0, ge=0, description="Total cache access count")
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def validate_invariants(self) -> Self:
        """Validate state and URI invariants.

        Returns:
            The validated CollateralBundle instance.

        Raises:
            ValueError: If active_uri is present when not APPROVED, or if
                quarantine_reason is missing when in QUARANTINED/REJECTED state.
        """
        if self.state != CollateralState.APPROVED and self.active_uri is not None:
            msg = f"active_uri can only be set when state is APPROVED, got {self.state}"
            raise ValueError(msg)

        if self.state == CollateralState.APPROVED and self.active_uri is None:
            msg = "active_uri must be provided when state is APPROVED"
            raise ValueError(msg)

        if (
            self.state in (CollateralState.QUARANTINED, CollateralState.REJECTED)
            and not self.quarantine_reason
        ):
            msg = f"quarantine_reason must be provided when state is {self.state}"
            raise ValueError(msg)

        return self

    def pin(self) -> Self:
        """Increment the active job reference pin count and update access timestamp.

        Returns:
            Updated CollateralBundle instance with incremented pin count.

        Notes/Architectural Intent:
            Active jobs pin collateral before execution to guarantee the artifact
            is immune to LRU garbage collection eviction while in flight.
        """
        now = datetime.now(UTC)
        return self.model_copy(
            update={
                "active_pin_count": self.active_pin_count + 1,
                "access_count": self.access_count + 1,
                "last_accessed_at": now,
                "updated_at": now,
            }
        )

    def unpin(self) -> Self:
        """Decrement the active job reference pin count and update access timestamp.

        Returns:
            Updated CollateralBundle instance with decremented pin count.

        Raises:
            ValueError: If active_pin_count is already 0.

        Notes/Architectural Intent:
            Jobs release their pins upon completion, failure, or cancellation,
            allowing ephemeral temporary artifacts to be safely reclaimed.
        """
        if self.active_pin_count <= 0:
            msg = f"Cannot unpin collateral bundle '{self.id}': active_pin_count is already 0"
            raise ValueError(msg)
        now = datetime.now(UTC)
        return self.model_copy(
            update={
                "active_pin_count": self.active_pin_count - 1,
                "last_accessed_at": now,
                "updated_at": now,
            }
        )

    def touch(self) -> Self:
        """Update the last_accessed_at timestamp and increment access_count.

        Returns:
            Updated CollateralBundle instance with refreshed LRU recency.

        Notes/Architectural Intent:
            Refreshes the LRU cache recency upon cache hits without modifying
            the reference pin count.
        """
        now = datetime.now(UTC)
        return self.model_copy(
            update={
                "access_count": self.access_count + 1,
                "last_accessed_at": now,
                "updated_at": now,
            }
        )


class CollateralGcSettingsStatus(BaseModel):
    """Effective CAS collateral GC configuration and ClusterSettingsPort metadata.

    Args:
        enabled: Whether background ``CollateralGcRunner`` is enabled.
        interval_seconds: Interval in seconds between periodic GC sweeps.
        max_age_seconds: Default TTL in seconds for temporary bundles without explicit TTL.
        high_watermark_bytes: Optional temporary storage ceiling triggering LRU eviction.
        runner_active: Whether the background ``CollateralGcRunner`` loop is currently active.
        source: Effective configuration origin (``env`` or ``persisted``).
        precedence: Active ``SettingsPrecedenceMode``.
        config_drift: True if startup env defaults differ from persisted ``base_config_hash``.
        has_persisted_override: True if a persisted override record exists in storage.
        updated_at: UTC timestamp of the last persisted override, if any.
        updated_by: Actor identity of the last persisted override, if any.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = Field(
        default=True,
        description="Whether background CollateralGcRunner is enabled",
    )
    interval_seconds: float = Field(
        default=300.0,
        gt=0.0,
        description="Interval in seconds between periodic GC sweeps",
    )
    max_age_seconds: int | None = Field(
        default=86400,
        ge=1,
        description="Default TTL in seconds for temporary collateral bundles",
    )
    high_watermark_bytes: int | None = Field(
        default=None,
        ge=1,
        description="Optional temporary storage high-watermark ceiling in bytes",
    )
    runner_active: bool = Field(
        default=False,
        description="Whether the background CollateralGcRunner loop is currently active",
    )
    source: SettingSource = Field(
        default=SettingSource.ENV,
        description="Effective configuration origin",
    )
    precedence: SettingsPrecedenceMode = Field(
        default=SettingsPrecedenceMode.PERSISTED_WINS,
        description="Active cluster settings precedence policy",
    )
    config_drift: bool = Field(
        default=False,
        description="True if startup env defaults differ from persisted base_config_hash",
    )
    has_persisted_override: bool = Field(
        default=False,
        description="True if a persisted override exists in ClusterSettingsPort",
    )
    updated_at: datetime | None = Field(
        default=None,
        description="UTC timestamp of last persisted override",
    )
    updated_by: str | None = Field(
        default=None,
        description="Actor identity of last persisted override",
    )


__all__ = [
    "can_transition_collateral",
    "CollateralBundle",
    "CollateralGcSettingsStatus",
    "CollateralKind",
    "CollateralState",
    "CollateralTier",
    "VALID_COLLATERAL_TRANSITIONS",
]
