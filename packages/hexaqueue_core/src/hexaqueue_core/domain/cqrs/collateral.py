"""Collateral registry and GC CQRS contracts."""

from hexastack_core.domain import Command, Query
from pydantic import BaseModel, ConfigDict, Field

from hexaqueue_core.domain.collateral import CollateralKind, CollateralTier


class RegisterCollateralCommand(Command):
    """Command to register and stage collateral assets for job execution.

    Args:
        name: Logical name of the collateral asset.
        version: Semantic or content version tag.
        checksum_sha256: Cryptographic SHA256 digest of payload.
        size_bytes: Payload length in bytes.
        tier: Retention and distribution tier.
        kind: Kind/type of collateral asset.
        target_path: Container destination path.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    checksum_sha256: str = Field(description="Expected SHA256 hex digest")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    kind: CollateralKind = Field(
        default=CollateralKind.BUNDLE, description="Collateral artifact kind"
    )
    name: str = Field(description="Collateral asset name")
    size_bytes: int = Field(gt=0, description="Payload size in bytes")
    target_path: str = Field(default="", description="Target destination path")
    tier: CollateralTier = Field(
        default=CollateralTier.TEMPORARY, description="Collateral retention tier"
    )
    ttl_seconds: int | None = Field(
        default=None,
        ge=1,
        description="Optional custom time-to-live in seconds for TEMPORARY collateral",
    )
    user_id: str = Field(default="default", description="Submitting user identity")
    version: str = Field(default="latest", description="Version string")


class PinCollateralCommand(Command):
    """Command to declare active execution pinning on a collateral bundle.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class UnpinCollateralCommand(Command):
    """Command to release active execution pinning on a collateral bundle.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class EvictExpiredCollateralCommand(Command):
    """Command to trigger garbage collection eviction of expired temporary collateral.

    Args:
        max_age_seconds: Optional default TTL in seconds since last access.
        high_watermark_bytes: Optional storage capacity threshold in bytes.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    high_watermark_bytes: int | None = Field(
        default=None,
        ge=1,
        description="Optional storage budget high watermark in bytes",
    )
    max_age_seconds: int | None = Field(
        default=None, ge=1, description="Optional maximum age in seconds"
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class GetCollateralBundleQuery(Query):
    """Query to retrieve metadata for a collateral bundle.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Requesting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class ListCollateralQuery(Query):
    """Query to list collateral bundles visible to the requesting identity.

    Args:
        user_id: Requesting user identity.
        elevate: Explicit administrative privilege elevation flag.

    Notes/Architectural Intent:
        Non-elevated callers receive only bundles where ``owner == user_id``.
        Elevated administrators receive all bundles across owners.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class PromoteCollateralCommand(Command):
    """Command to promote TEMPORARY collateral to PERMANENT retention tier.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.

    Notes/Architectural Intent:
        Exempts golden images and critical datasets from LRU/TTL garbage
        collection eviction. Requires administrative elevation.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class DeleteCollateralCommand(Command):
    """Command to delete an unused collateral bundle from CAS storage.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.

    Notes/Architectural Intent:
        Deletion is strictly guarded when the bundle is pinned or referenced by
        any non-terminal job's ``collateral_ids``. Non-admin users may only
        delete their own unused TEMPORARY bundles.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class PurgeUnusedCollateralResult(BaseModel):
    """Structured result returned by ``PurgeUnusedCollateralCommand``.

    Args:
        deleted_ids: Collateral bundle IDs purged (or eligible if ``dry_run=True``).
        deleted_count: Number of purged (or eligible) bundles.
        reclaimed_bytes: Total CAS payload bytes reclaimed (or reclaimable).
        skipped_in_use_count: Count of temporary bundles skipped because they are pinned or referenced by non-terminal jobs.
        dry_run: Whether the operation was executed as a non-destructive preview.

    Notes/Architectural Intent:
        Provides an auditable summary for both dry-run previews in the Dashboard/CLI
        and actual CAS cleanup operations.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    deleted_count: int = Field(
        default=0, ge=0, description="Number of purged or eligible bundles"
    )
    deleted_ids: list[str] = Field(
        default_factory=list, description="Purged or eligible bundle identifiers"
    )
    dry_run: bool = Field(default=False, description="Dry-run preview flag")
    reclaimed_bytes: int = Field(
        default=0, ge=0, description="Total reclaimed or reclaimable bytes"
    )
    skipped_in_use_count: int = Field(
        default=0,
        ge=0,
        description="Count of temporary bundles skipped due to pins or active jobs",
    )


class PurgeUnusedCollateralCommand(Command):
    """Command to purge unused TEMPORARY collateral bundles without waiting for TTL expiry.

    Args:
        user_id: Submitting user identity.
        elevate: Explicit administrative privilege elevation flag.
        all_owners: When True, purge across all owners (requires ``elevate=True``).
        target_user_id: Optional specific owner to purge (requires ``elevate=True``
            when ``target_user_id != user_id``).
        dry_run: When True, compute eligible bundles and bytes without deleting.

    Notes/Architectural Intent:
        Supports three scopes: mine (default), specific user (``target_user_id``),
        and all owners (``all_owners=True``). Never deletes ``CollateralTier.PERMANENT``
        bundles, pinned bundles (``active_pin_count > 0``), or bundles referenced by
        any non-terminal job.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    all_owners: bool = Field(
        default=False,
        description="Purge unused temporary bundles across all owners (admin only)",
    )
    dry_run: bool = Field(
        default=False, description="Preview eligible bundles without deleting"
    )
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    target_user_id: str | None = Field(
        default=None,
        description="Optional target owner whose unused temporary bundles to purge",
    )
    user_id: str = Field(default="default", description="Submitting user identity")


class FindCollateralByChecksumQuery(Query):
    """Query to look up an approved collateral bundle by SHA-256 CAS digest.

    Args:
        sha256_checksum: Hexadecimal 64-character SHA-256 digest.
        user_id: Requesting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    sha256_checksum: str = Field(
        min_length=64, max_length=64, description="Hexadecimal SHA-256 checksum digest"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class GetCollateralDownloadUrlQuery(Query):
    """Query to vend a presigned or direct download URL for approved collateral.

    Args:
        collateral_id: Target collateral bundle identifier.
        user_id: Requesting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    collateral_id: str = Field(description="Collateral bundle identifier")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class GetCollateralGcConfigQuery(Query):
    """Query to retrieve effective CAS collateral GC settings and drift metadata."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(default=False, description="Administrative elevation flag")
    user_id: str = Field(default="default", description="Requesting user identity")


class UpdateCollateralGcConfigCommand(Command):
    """Command to update and persist CAS collateral GC configuration (admin only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clear_high_watermark: bool = Field(
        default=False, description="Clear high_watermark_bytes back to None"
    )
    clear_max_age: bool = Field(
        default=False, description="Clear max_age_seconds back to None"
    )
    elevate: bool = Field(default=False, description="Administrative elevation flag")
    enabled: bool | None = Field(
        default=None, description="Enable or disable background CollateralGcRunner"
    )
    high_watermark_bytes: int | None = Field(
        default=None, ge=1, description="Optional storage ceiling in bytes"
    )
    interval_seconds: float | None = Field(
        default=None, gt=0.0, description="Sweep interval in seconds"
    )
    max_age_seconds: int | None = Field(
        default=None, ge=1, description="Default temporary bundle TTL in seconds"
    )
    user_id: str = Field(default="default", description="Submitting user identity")
