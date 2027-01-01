"""Unit and property tests for multi-cloud worker golden image pointer models."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.images import (
    ImageArch,
    ImageBuildTrigger,
    ImageLifecycleState,
    ImagePointerCatalog,
    PinnedImagePointer,
    WorkerImageRecord,
    make_pointer_key,
)


def _sample_pointer(
    *,
    active: str | None = "img-a",
    previous: str | None = None,
) -> PinnedImagePointer:
    return PinnedImagePointer(
        csp=CspProvider.GCP,
        region="us-west4",
        role="worker",
        arch=ImageArch.AMD64,
        active_image_id=active,
        previous_image_id=previous,
    )


class TestWorkerImageRecord:
    """Tests for WorkerImageRecord promotability rules."""

    def test_candidate_with_zero_critical_is_promotable(self) -> None:
        """A passed candidate with zero critical CVEs can be promoted."""
        record = WorkerImageRecord(
            image_id="hq-worker-abc-20261231",
            csp=CspProvider.GCP,
            region="us-west4",
            state=ImageLifecycleState.CANDIDATE,
            trigger=ImageBuildTrigger.ROUTINE,
            trivy_status="passed",
            trivy_critical=0,
            trivy_high=0,
        )
        promotable = record.is_promotable
        assert promotable is True

    @pytest.mark.parametrize(
        ("state", "trivy_status", "critical"),
        [
            (ImageLifecycleState.BLOCKED, "blocked", 1),
            (ImageLifecycleState.CANDIDATE, "blocked", 0),
            (ImageLifecycleState.CANDIDATE, "passed", 2),
            (ImageLifecycleState.BUILDING, "passed", 0),
            (ImageLifecycleState.PRUNED, "passed", 0),
            (ImageLifecycleState.ACTIVE, "passed", 0),
        ],
    )
    def test_non_eligible_records_are_not_promotable(
        self,
        state: ImageLifecycleState,
        trivy_status: str,
        critical: int,
    ) -> None:
        """Blocked, critical-CVE, building, pruned, or active records are rejected."""
        record = WorkerImageRecord(
            image_id="hq-worker-xyz",
            csp=CspProvider.GCP,
            region="us-west4",
            state=state,
            trivy_status=trivy_status,
            trivy_critical=critical,
        )
        promotable = record.is_promotable
        assert promotable is False


class TestPointerKey:
    """Tests for canonical pointer key formatting."""

    def test_make_pointer_key_normalizes_enums(self) -> None:
        """Enums are normalized to lowercase colon-separated keys."""
        key = make_pointer_key(CspProvider.GCP, "us-west4", "worker", ImageArch.AMD64)
        assert key == "gcp:us-west4:worker:amd64"

    @pytest.mark.parametrize(("region", "role"), [("", "worker"), ("us-west4", " ")])
    def test_make_pointer_key_rejects_blank_segments(
        self, region: str, role: str
    ) -> None:
        """Empty region or role raises ValueError."""
        with pytest.raises(ValueError, match="non-empty"):
            make_pointer_key(CspProvider.GCP, region, role)


class TestPinnedImagePointer:
    """Tests for pure promote and rollback transitions."""

    def test_promote_rotates_active_to_previous(self) -> None:
        """Promoting a new candidate rotates active -> previous."""
        pointer = _sample_pointer(active="img-1", previous=None)
        updated = pointer.with_promoted(
            "img-2", actor="admin@example.com", timestamp="2026-12-31T00:00:00+00:00"
        )
        assert updated.active_image_id == "img-2"
        assert updated.previous_image_id == "img-1"
        assert updated.updated_by == "admin@example.com"
        assert updated.updated_at == "2026-12-31T00:00:00+00:00"
        pinned = updated.pinned_ids()
        assert pinned == frozenset({"img-2", "img-1"})

    def test_promote_rejects_already_active_image(self) -> None:
        """No-op promotion of the current active image raises ValueError."""
        pointer = _sample_pointer(active="img-1", previous="img-0")
        with pytest.raises(ValueError, match="already active"):
            pointer.with_promoted("img-1", actor="admin@example.com")

    def test_promote_rejects_blank_image_or_actor(self) -> None:
        """Blank image ID or actor fails validation."""
        pointer = _sample_pointer(active="img-1")
        with pytest.raises(ValueError, match="image_id"):
            pointer.with_promoted("  ", actor="admin@example.com")
        with pytest.raises(ValueError, match="actor"):
            pointer.with_promoted("img-2", actor="  ")

    def test_rollback_swaps_active_and_previous(self) -> None:
        """Rollback restores previous as active and retains former active."""
        pointer = _sample_pointer(active="img-2", previous="img-1")
        rolled = pointer.with_rollback(
            actor="ops@example.com", timestamp="2026-12-31T01:00:00+00:00"
        )
        assert rolled.active_image_id == "img-1"
        assert rolled.previous_image_id == "img-2"
        assert rolled.updated_by == "ops@example.com"

    def test_rollback_without_previous_raises(self) -> None:
        """Rollback fails when no previous image is recorded."""
        pointer = _sample_pointer(active="img-1", previous=None)
        with pytest.raises(ValueError, match="No previous image"):
            pointer.with_rollback(actor="ops@example.com")

    def test_rollback_rejects_blank_actor(self) -> None:
        """Rollback rejects blank actor."""
        pointer = _sample_pointer(active="img-2", previous="img-1")
        with pytest.raises(ValueError, match="actor"):
            pointer.with_rollback(actor="")

    @given(
        img_a=st.text(min_size=1, max_size=24).filter(lambda s: s.strip() != ""),
        img_b=st.text(min_size=1, max_size=24).filter(lambda s: s.strip() != ""),
    )
    def test_double_rollback_is_involution(self, img_a: str, img_b: str) -> None:
        """Rolling back twice restores the original active/previous pair."""
        pointer = _sample_pointer(active=img_a.strip(), previous=img_b.strip())
        once = pointer.with_rollback(actor="admin")
        twice = once.with_rollback(actor="admin")
        assert twice.active_image_id == pointer.active_image_id
        assert twice.previous_image_id == pointer.previous_image_id


class TestImagePointerCatalog:
    """Tests for ImagePointerCatalog lookup and mutations."""

    def test_catalog_promote_and_rollback(self) -> None:
        """Catalog delegates promote/rollback cleanly without mutating original."""
        pointer = _sample_pointer(active="img-1", previous=None)
        catalog = ImagePointerCatalog(pointers={pointer.key: pointer})
        promoted = catalog.promote(
            pointer.key,
            image_id="img-2",
            actor="admin",
            timestamp="2026-12-31T00:00:00+00:00",
        )
        assert catalog.get_pointer(pointer.key).active_image_id == "img-1"
        assert promoted.get_pointer(pointer.key).active_image_id == "img-2"
        assert promoted.get_pointer(pointer.key).previous_image_id == "img-1"

        rolled = promoted.rollback(
            pointer.key,
            actor="admin",
            timestamp="2026-12-31T00:05:00+00:00",
        )
        assert rolled.get_pointer(pointer.key).active_image_id == "img-1"
        assert rolled.get_pointer(pointer.key).previous_image_id == "img-2"

    def test_catalog_missing_key_raises_key_error(self) -> None:
        """Unknown pointer key raises KeyError."""
        catalog = ImagePointerCatalog()
        with pytest.raises(KeyError, match="gcp:us-west4:worker:amd64"):
            catalog.get_pointer("gcp:us-west4:worker:amd64")

    def test_resolve_pointer_prefers_pool_override_with_fallback(self) -> None:
        """Pool-specific canary override takes precedence over arch default."""
        default_ptr = PinnedImagePointer(
            csp=CspProvider.OCI,
            region="us-phoenix-1",
            role="worker",
            arch=ImageArch.ARM64,
            active_image_id="ocid-stable",
        )
        canary_ptr = PinnedImagePointer(
            csp=CspProvider.OCI,
            region="us-phoenix-1",
            role="worker",
            arch=ImageArch.ARM64,
            pool="a4",
            active_image_id="ocid-canary",
        )
        catalog = ImagePointerCatalog(
            pointers={default_ptr.key: default_ptr, canary_ptr.key: canary_ptr}
        )
        assert canary_ptr.key == "oci:us-phoenix-1:worker:arm64:a4"
        assert (
            catalog.resolve_pointer(
                CspProvider.OCI, "us-phoenix-1", arch=ImageArch.ARM64, pool="a4"
            ).active_image_id
            == "ocid-canary"
        )
        assert (
            catalog.resolve_pointer(
                CspProvider.OCI, "us-phoenix-1", arch=ImageArch.ARM64, pool="a1"
            ).active_image_id
            == "ocid-stable"
        )
