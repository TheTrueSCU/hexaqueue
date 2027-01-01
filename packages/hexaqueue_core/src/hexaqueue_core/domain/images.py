"""Pure domain models for multi-cloud worker golden image pointers (#504).

Notes/Architectural Intent:
    Separates the immutable golden-image lifecycle state machine
    (``BUILDING -> CANDIDATE -> ACTIVE -> PREVIOUS -> PRUNED`` / ``BLOCKED``)
    from collateral tarball quarantine scanning. Pointer rotation is pure and
    side-effect free so CLI commands, dashboard endpoints, and OpenTofu variable
    rendering share a single validated schema.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from hexaqueue_core.domain.config import CspProvider


class ImageLifecycleState(StrEnum):
    """Lifecycle state for a cloud-native worker golden image.

    Notes/Architectural Intent:
        ``ACTIVE`` and ``PREVIOUS`` are pin-protected and must never be deleted
        by automated candidate pruning.
    """

    ACTIVE = "active"
    BLOCKED = "blocked"
    BUILDING = "building"
    CANDIDATE = "candidate"
    PREVIOUS = "previous"
    PRUNED = "pruned"


class ImageArch(StrEnum):
    """Target CPU architecture for a worker golden image."""

    AMD64 = "amd64"
    ARM64 = "arm64"


class ImageBuildTrigger(StrEnum):
    """Workflow trigger that produced a golden image candidate."""

    CHANGE = "change"
    ROUTINE = "routine"


class WorkerImageRecord(BaseModel):
    """Immutable metadata describing a single built golden image.

    Args:
        image_id: Native cloud image identifier or name.
        csp: Cloud provider owning this regional image.
        region: Native cloud region storing the image (e.g. ``us-west4``).
        role: Provisioned image role (e.g. ``worker``).
        arch: CPU architecture from ``ImageArch``.
        state: Current lifecycle state from ``ImageLifecycleState``.
        trigger: Build trigger from ``ImageBuildTrigger``.
        git_sha: Resolved source commit SHA baked into the image.
        build_date: UTC ISO-8601 or label timestamp of image creation.
        trivy_status: Trivy gate outcome (``passed``, ``blocked``, or ``skipped``).
        trivy_critical: Count of fixable CRITICAL CVEs reported by Trivy.
        trivy_high: Count of fixable HIGH CVEs reported by Trivy.

    Notes/Architectural Intent:
        Mirrors the ``hq-*`` cloud labels written by
        ``deploy/scripts/build_gcp_worker_image.sh`` so cloud inventory and the
        durable pointer catalog speak the same typed contract.
    """

    image_id: str = Field(min_length=1)
    csp: CspProvider
    region: str = Field(min_length=1)
    role: str = "worker"
    arch: ImageArch = ImageArch.AMD64
    state: ImageLifecycleState = ImageLifecycleState.CANDIDATE
    trigger: ImageBuildTrigger = ImageBuildTrigger.ROUTINE
    git_sha: str = ""
    build_date: str = ""
    trivy_status: str = "unknown"
    trivy_critical: int = Field(default=0, ge=0)
    trivy_high: int = Field(default=0, ge=0)

    @property
    def is_promotable(self) -> bool:
        """Return whether this image is eligible for manual promotion.

        Returns:
            ``True`` when the image is a non-blocked candidate or previous image
            with zero critical Trivy failures.

        Notes/Architectural Intent:
            Prevents accidental promotion of ``BLOCKED``, ``BUILDING``, or
            ``PRUNED`` images across both CLI and dashboard surfaces.
        """
        return (
            self.state in {ImageLifecycleState.CANDIDATE, ImageLifecycleState.PREVIOUS}
            and self.trivy_status != "blocked"
            and self.trivy_critical == 0
        )


def make_pointer_key(
    csp: CspProvider | str,
    region: str,
    role: str = "worker",
    arch: ImageArch | str = ImageArch.AMD64,
    pool: str | None = None,
) -> str:
    """Build the canonical lookup key for a pinned image pointer.

    Args:
        csp: Cloud provider enum or lowercase value.
        region: Native cloud region name.
        role: Image role (defaults to ``"worker"``).
        arch: CPU architecture enum or lowercase value.
        pool: Optional pool name for canary pinning overrides (e.g. ``"a4"``).

    Returns:
        Canonical key ``"<csp>:<region>:<role>:<arch>"`` or
        ``"<csp>:<region>:<role>:<arch>:<pool>"`` when ``pool`` is provided.

    Raises:
        ValueError: If ``region`` or ``role`` is empty.

    Notes/Architectural Intent:
        Keying by ``(csp, region, role, arch[, pool])`` guarantees arch-specific
        and regional stores never collide while allowing individual pools to be
        canary-pinned to a different build without affecting sibling pools.
    """
    csp_val = (csp.value if isinstance(csp, CspProvider) else str(csp)).lower()
    arch_val = (arch.value if isinstance(arch, ImageArch) else str(arch)).lower()
    clean_region = region.strip()
    clean_role = role.strip()
    if not clean_region or not clean_role:
        msg = "region and role must be non-empty strings"
        raise ValueError(msg)
    base_key = f"{csp_val}:{clean_region}:{clean_role}:{arch_val}"
    clean_pool = pool.strip().lower() if pool else ""
    return f"{base_key}:{clean_pool}" if clean_pool else base_key


class PinnedImagePointer(BaseModel):
    """Authoritative active/previous golden-image pins for one CSP slot.

    Args:
        csp: Target cloud provider.
        region: Native cloud region storing the custom images.
        role: Image role (e.g. ``worker``).
        arch: Target CPU architecture.
        active_image_id: Currently pinned production image ID (or ``None``).
        previous_image_id: Last active image ID retained for rollback.
        updated_at: ISO-8601 UTC timestamp of the last promote/rollback action.
        updated_by: Actor identifier recorded for audit correlation.

    Notes/Architectural Intent:
        Explicitly tracks both ``active_image_id`` and ``previous_image_id`` as
        a two-layer reclamation guard alongside cloud ``hq-state`` labels.
    """

    csp: CspProvider
    region: str = Field(min_length=1)
    role: str = "worker"
    arch: ImageArch = ImageArch.AMD64
    pool: str | None = None
    active_image_id: str | None = None
    previous_image_id: str | None = None
    updated_at: str | None = None
    updated_by: str | None = None

    @property
    def key(self) -> str:
        """Return the canonical pointer key for this slot."""
        return make_pointer_key(self.csp, self.region, self.role, self.arch, self.pool)

    def pinned_ids(self) -> frozenset[str]:
        """Return all image IDs protected from automated pruning.

        Returns:
            Frozen set containing non-empty active and previous image IDs.

        Notes/Architectural Intent:
            Used by pruning logic as the authoritative safety layer even if
            cloud labels drift.
        """
        return frozenset(
            image_id
            for image_id in (self.active_image_id, self.previous_image_id)
            if image_id
        )

    def with_promoted(
        self,
        image_id: str,
        actor: str,
        timestamp: str | None = None,
    ) -> PinnedImagePointer:
        """Return a new pointer promoting ``image_id`` to active.

        Args:
            image_id: Validated candidate or rollback image ID to pin as active.
            actor: Identifier of the admin performing the promotion.
            timestamp: Optional ISO-8601 UTC timestamp (defaults to now).

        Returns:
            Updated immutable ``PinnedImagePointer`` with the prior active image
            rotated into ``previous_image_id``.

        Raises:
            ValueError: If ``image_id`` or ``actor`` is blank, or if ``image_id``
                is already active.

        Notes/Architectural Intent:
            Pure state transition that leaves ``previous_image_id`` intact on a
            rejected no-op promotion.
        """
        clean_id = image_id.strip()
        clean_actor = actor.strip()
        if not clean_id:
            msg = "image_id must be a non-empty string"
            raise ValueError(msg)
        if not clean_actor:
            msg = "actor must be a non-empty string"
            raise ValueError(msg)
        if clean_id == self.active_image_id:
            msg = f"Image '{clean_id}' is already active for {self.key}"
            raise ValueError(msg)
        ts = timestamp or datetime.now(tz=UTC).isoformat()
        return self.model_copy(
            update={
                "active_image_id": clean_id,
                "previous_image_id": self.active_image_id,
                "updated_at": ts,
                "updated_by": clean_actor,
            }
        )

    def with_rollback(
        self,
        actor: str,
        timestamp: str | None = None,
    ) -> PinnedImagePointer:
        """Return a new pointer swapping ``active`` and ``previous`` image IDs.

        Args:
            actor: Identifier of the admin performing the rollback.
            timestamp: Optional ISO-8601 UTC timestamp (defaults to now).

        Returns:
            Updated ``PinnedImagePointer`` with ``previous_image_id`` promoted
            back to ``active_image_id`` and the former active saved as previous.

        Raises:
            ValueError: If ``previous_image_id`` is unset or ``actor`` is blank.

        Notes/Architectural Intent:
            Swapping rather than discarding preserves instant forward-rollback
            if a rollback itself needs to be reverted.
        """
        clean_actor = actor.strip()
        if not clean_actor:
            msg = "actor must be a non-empty string"
            raise ValueError(msg)
        if not self.previous_image_id:
            msg = f"No previous image recorded to roll back to for {self.key}"
            raise ValueError(msg)
        ts = timestamp or datetime.now(tz=UTC).isoformat()
        return self.model_copy(
            update={
                "active_image_id": self.previous_image_id,
                "previous_image_id": self.active_image_id,
                "updated_at": ts,
                "updated_by": clean_actor,
            }
        )


class ImagePointerCatalog(BaseModel):
    """YAML-serializable catalog of pinned golden-image pointers.

    Args:
        version: Schema version identifier.
        pointers: Mapping from canonical pointer key to ``PinnedImagePointer``.

    Notes/Architectural Intent:
        Persisted under ``deploy/topologies/worker-images.yaml`` so pinned image
        promotions remain auditable via Git as well as the controller audit log.
    """

    version: str = "1"
    pointers: dict[str, PinnedImagePointer] = Field(default_factory=dict)

    def resolve_pointer(
        self,
        csp: CspProvider | str,
        region: str,
        role: str = "worker",
        arch: ImageArch | str = ImageArch.AMD64,
        pool: str | None = None,
    ) -> PinnedImagePointer:
        """Resolve a pointer using pool-specific override with arch-default fallback.

        Args:
            csp: Cloud provider enum or lowercase string.
            region: Native cloud region name.
            role: Image role (defaults to ``"worker"``).
            arch: CPU architecture enum or lowercase string.
            pool: Optional pool override name (e.g. ``"a4"``).

        Returns:
            Matching pool-specific ``PinnedImagePointer`` when present,
            otherwise the shared ``<csp>:<region>:<role>:<arch>`` pointer.

        Raises:
            KeyError: If neither pool override nor default pointer exists.

        Notes/Architectural Intent:
            Enables canarying an updated golden image on a single pool while
            keeping all sibling pools on the stable default without duplicating
            pointer entries.
        """
        if pool:
            pool_key = make_pointer_key(csp, region, role, arch, pool=pool)
            if pool_key in self.pointers:
                return self.pointers[pool_key]
        default_key = make_pointer_key(csp, region, role, arch)
        return self.get_pointer(default_key)

    def get_pointer(self, key: str) -> PinnedImagePointer:
        """Fetch a pointer entry by canonical key.

        Args:
            key: Canonical pointer key from ``make_pointer_key``.

        Returns:
            Matching ``PinnedImagePointer``.

        Raises:
            KeyError: If no pointer is registered for ``key``.
        """
        if key not in self.pointers:
            msg = f"No pinned image pointer found for '{key}'"
            raise KeyError(msg)
        return self.pointers[key]

    def promote(
        self,
        key: str,
        image_id: str,
        actor: str,
        timestamp: str | None = None,
    ) -> ImagePointerCatalog:
        """Return a new catalog with ``image_id`` promoted for ``key``.

        Args:
            key: Canonical pointer key.
            image_id: Image ID to pin as active.
            actor: Admin identifier performing the promotion.
            timestamp: Optional ISO-8601 UTC timestamp.

        Returns:
            Updated ``ImagePointerCatalog``.

        Raises:
            KeyError: If ``key`` is not present in ``pointers``.
            ValueError: If promotion validation fails.
        """
        updated_pointer = self.get_pointer(key).with_promoted(
            image_id=image_id,
            actor=actor,
            timestamp=timestamp,
        )
        new_pointers = dict(self.pointers)
        new_pointers[key] = updated_pointer
        return self.model_copy(update={"pointers": new_pointers})

    def rollback(
        self,
        key: str,
        actor: str,
        timestamp: str | None = None,
    ) -> ImagePointerCatalog:
        """Return a new catalog with ``key`` rolled back to its previous image.

        Args:
            key: Canonical pointer key.
            actor: Admin identifier performing the rollback.
            timestamp: Optional ISO-8601 UTC timestamp.

        Returns:
            Updated ``ImagePointerCatalog``.

        Raises:
            KeyError: If ``key`` is not present in ``pointers``.
            ValueError: If rollback validation fails.
        """
        updated_pointer = self.get_pointer(key).with_rollback(
            actor=actor,
            timestamp=timestamp,
        )
        new_pointers = dict(self.pointers)
        new_pointers[key] = updated_pointer
        return self.model_copy(update={"pointers": new_pointers})


__all__ = [
    "ImageArch",
    "ImageBuildTrigger",
    "ImageLifecycleState",
    "ImagePointerCatalog",
    "make_pointer_key",
    "PinnedImagePointer",
    "WorkerImageRecord",
]
