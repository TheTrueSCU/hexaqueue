"""Unit tests for hexaqueue_dashboard.adapters.ui.placement_view (#315)."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

from hexaqueue_core.domain.placement_explanation import (
    NativePlacementDetail,
    PlacementReasonCode,
    build_placement_explanation,
)
from hexaqueue_dashboard.adapters.ui.placement_view import (
    format_native_placement_rows,
    format_placement_summary_rows,
    render_placement_explanation_card,
)


class _FakeUI:
    def __init__(self, el_cls: type[Any]) -> None:
        self._el_cls = el_cls
        self.labels: list[str] = []
        self.expansions: list[str] = []

    def card(self) -> Any:
        return self._el_cls()

    def row(self) -> Any:
        return self._el_cls()

    def label(self, text: str) -> Any:
        self.labels.append(text)
        return self._el_cls(text)

    def expansion(self, text: str) -> object:
        self.expansions.append(text)
        return nullcontext()


def test_normalized_rows_exclude_native_identifiers(fake_el: type[Any]) -> None:
    native = NativePlacementDetail(
        provider="oci",
        region="us-ashburn-1",
        instance_id="ocid1.instance.secret",
    )
    dto = build_placement_explanation(
        job_id="job-1",
        reason_code=PlacementReasonCode.SPILLOVER_QUEUE_WAIT_EXCEEDED,
        pool_label="burst",
        resource_profile="x86",
        queue_tier="batch",
        preemptible=True,
        native_detail=native,
        include_native=False,
    )
    rows = dict(format_placement_summary_rows(dto))
    assert rows["Status"] == "Placed"
    assert rows["Pool"] == "burst"
    assert rows["Preemptible"] == "Yes"
    assert format_native_placement_rows(dto) == []

    ui = _FakeUI(fake_el)
    render_placement_explanation_card(ui, dto)
    assert ui.expansions == []
    assert "Where this job ran" in ui.labels
    assert all("ocid1." not in lbl for lbl in ui.labels)


def test_privileged_view_renders_native_expansion(fake_el: type[Any]) -> None:
    native = NativePlacementDetail(
        provider="oci",
        region="us-phoenix-1",
        availability_domain="AD-1",
        instance_id="ocid1.instance.priv",
    )
    dto = build_placement_explanation(
        job_id="job-2",
        reason_code=PlacementReasonCode.WAITING_FOR_CAPACITY,
        is_pending=True,
        native_detail=native,
        include_native=True,
    )
    rows = dict(format_placement_summary_rows(dto))
    assert rows["Status"] == "Waiting"
    native_rows = dict(format_native_placement_rows(dto))
    assert native_rows["Region"] == "us-phoenix-1"
    assert "Subnet ID" not in native_rows

    ui = _FakeUI(fake_el)
    render_placement_explanation_card(ui, dto)
    assert ui.expansions == ["Native cloud details"]
    assert "Where this job is waiting" in ui.labels
    assert "ocid1.instance.priv" in ui.labels
