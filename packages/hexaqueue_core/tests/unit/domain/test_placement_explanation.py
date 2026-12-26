"""Unit and Hypothesis property tests for job placement explanations (#315)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from hexaqueue_core.domain.placement_explanation import (
    NativePlacementDetail,
    PlacementReasonCode,
    build_placement_explanation,
    coerce_placement_reason_code,
    render_placement_reason,
)


class TestPlacementExplanation:
    def test_unknown_code_degrades_gracefully(self) -> None:
        assert (
            coerce_placement_reason_code("not_a_real_code")
            == PlacementReasonCode.UNKNOWN
        )
        assert coerce_placement_reason_code(None) == PlacementReasonCode.UNKNOWN
        msg = render_placement_reason("mystery_code")
        assert msg == "Placement reason is unavailable."

    def test_detail_suffix_rendered(self) -> None:
        msg = render_placement_reason(PlacementReasonCode.CAPABILITY_MATCH, "gpu:a100")
        assert "gpu:a100" in msg

    def test_normalized_strips_native_detail(self) -> None:
        native = NativePlacementDetail(
            provider="oci",
            region="us-ashburn-1",
            availability_domain="AD-1",
            instance_id="ocid1.instance.oc1.iad.secret123",
            subnet_id="ocid1.subnet.oc1.iad.secret456",
        )
        normalized = build_placement_explanation(
            job_id="job-1",
            reason_code=PlacementReasonCode.PRIMARY_CAPACITY_EXHAUSTED,
            pool_label="burst",
            resource_profile="x86",
            preemptible=True,
            native_detail=native,
            include_native=False,
        )
        assert normalized.native_detail is None
        dumped = normalized.model_dump_json()
        assert "ocid1." not in dumped
        assert "us-ashburn-1" not in dumped
        assert "AD-1" not in dumped

        privileged = build_placement_explanation(
            job_id="job-1",
            reason_code=PlacementReasonCode.PRIMARY_CAPACITY_EXHAUSTED,
            pool_label="burst",
            resource_profile="x86",
            preemptible=True,
            native_detail=native,
            include_native=True,
        )
        assert privileged.native_detail == native

    @given(
        job_id=st.text(min_size=1, max_size=32),
        raw_code=st.one_of(
            st.none(),
            st.sampled_from(list(PlacementReasonCode)),
            st.text(max_size=30),
        ),
        instance_id=st.text(min_size=8, max_size=40).map(
            lambda s: f"ocid1.instance.{s}"
        ),
    )
    def test_property_normalized_never_leaks_provider_ids(
        self,
        job_id: str,
        raw_code: str | PlacementReasonCode | None,
        instance_id: str,
    ) -> None:
        native = NativePlacementDetail(
            provider="oci",
            region="us-phoenix-1",
            instance_id=instance_id,
        )
        dto = build_placement_explanation(
            job_id=job_id,
            reason_code=raw_code,
            native_detail=native,
            include_native=False,
        )
        assert isinstance(dto.reason_code, PlacementReasonCode)
        assert dto.explanation
        assert dto.native_detail is None
        payload = dto.model_dump_json()
        assert instance_id not in payload
        assert "us-phoenix-1" not in payload

    @pytest.mark.parametrize("code", list(PlacementReasonCode))
    def test_every_enum_code_has_non_empty_message(
        self, code: PlacementReasonCode
    ) -> None:
        assert render_placement_reason(code).strip() != ""
