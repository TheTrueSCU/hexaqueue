"""Unit tests for the dashboard Audit Trail and residency provenance view (#234)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from hexaqueue_core.domain.rbac import AuditLogEntry
from hexaqueue_core.domain.security import BoundaryAuditRecord
from hexaqueue_dashboard.adapters.ui.audit_view import (
    build_audit_rows,
    filter_audit_records,
    format_residency_provenance_rows,
    load_dashboard_audit_records,
    rbac_entry_to_boundary_record,
    render_audit_trail_section,
)


class _FakeElement:
    def __init__(self, kind: str, **kwargs: Any) -> None:
        self.kind = kind
        self.kwargs = kwargs
        self.props_list: list[str] = []

    def __enter__(self) -> _FakeElement:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def classes(self, *_args: object) -> _FakeElement:
        return self

    def props(self, value: str) -> _FakeElement:
        self.props_list.append(value)
        return self


class _FakeUI:
    def __init__(self) -> None:
        self.elements: list[_FakeElement] = []

    def _add(self, kind: str, **kwargs: Any) -> _FakeElement:
        elem = _FakeElement(kind, **kwargs)
        self.elements.append(elem)
        return elem

    def card(self) -> _FakeElement:
        return self._add("card")

    def expansion(self, title: str) -> _FakeElement:
        return self._add("expansion", title=title)

    def row(self) -> _FakeElement:
        return self._add("row")

    def label(self, text: str) -> _FakeElement:
        return self._add("label", text=text)

    def input(self, **kwargs: Any) -> _FakeElement:
        return self._add("input", **kwargs)

    def select(self, **kwargs: Any) -> _FakeElement:
        return self._add("select", **kwargs)

    def table(self, **kwargs: Any) -> _FakeElement:
        return self._add("table", **kwargs)


def _sample_records() -> list[BoundaryAuditRecord]:
    base = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    return [
        BoundaryAuditRecord(
            audit_id="a-1",
            timestamp_utc=base,
            action="job_cancelled",
            authorization_verdict="ALLOWED",
            caller_spiffe_id="spiffe://hq.local/user/alice",
            target_boundary="/v1/jobs/j-1/cancel",
            target_resource_id="j-1",
            status_code=200,
        ),
        BoundaryAuditRecord(
            audit_id="a-2",
            timestamp_utc=base,
            action="node_cordoned",
            authorization_verdict="DENIED",
            caller_spiffe_id=None,
            target_boundary="/v1/nodes/n-7/cordon",
            target_resource_id="n-7",
            status_code=403,
        ),
    ]


def test_filter_audit_records_by_query_action_and_verdict() -> None:
    """Verify filtering handles search queries, exact actions, and verdicts."""
    records = _sample_records()

    all_recs = filter_audit_records(records, action="ALL", verdict="ALL")
    assert len(all_recs) == 2

    denied = filter_audit_records(records, verdict="DENIED")
    assert [r.audit_id for r in denied] == ["a-2"]

    by_action = filter_audit_records(records, action="job_cancelled")
    assert [r.audit_id for r in by_action] == ["a-1"]

    by_query = filter_audit_records(records, query="alice")
    assert [r.audit_id for r in by_query] == ["a-1"]


def test_build_audit_rows_shapes_defaults() -> None:
    """Verify build_audit_rows emits table-ready rows with safe anonymous fallback."""
    rows = build_audit_rows(_sample_records())
    assert len(rows) == 2
    assert rows[0]["actor"] == "spiffe://hq.local/user/alice"
    assert rows[1]["actor"] == "anonymous"
    assert rows[1]["status_code"] == "403"


def test_format_residency_provenance_rows_omits_blank_fields() -> None:
    """Verify residency formatting preserves order and skips missing/blank values."""
    assert format_residency_provenance_rows(None) == []
    rows = format_residency_provenance_rows(
        {
            "provider": "OCI",
            "region": "us-ashburn-1",
            "availability_domain": "  ",
            "vpc_id": "vcn-prod",
        }
    )
    assert rows == [
        ("Cloud Provider", "OCI"),
        ("Region", "us-ashburn-1"),
        ("VPC / VCN", "vcn-prod"),
    ]


def test_render_audit_trail_section_populated_and_empty() -> None:
    """Verify accessible rendering for both populated and empty audit trails."""
    ui = _FakeUI()
    render_audit_trail_section(
        ui,
        _sample_records(),
        residency={"provider": "OCI", "region": "us-ashburn-1"},
    )
    kinds = [e.kind for e in ui.elements]
    assert "expansion" in kinds
    assert "table" in kinds
    input_elems = [e for e in ui.elements if e.kind == "input"]
    assert any("aria-label=" in p for p in input_elems[0].props_list)
    select_elems = [e for e in ui.elements if e.kind == "select"]
    assert any("aria-label=" in p for p in select_elems[0].props_list)

    empty_ui = _FakeUI()
    render_audit_trail_section(empty_ui, [])
    labels = [e.kwargs.get("text", "") for e in empty_ui.elements if e.kind == "label"]
    assert any("No audit events" in text for text in labels)


def test_rbac_entry_to_boundary_record_and_loader() -> None:
    """Verify RBAC audit entries map cleanly into BoundaryAuditRecord rows."""
    allow_entry = AuditLogEntry(
        event_id="evt-1",
        timestamp="2026-12-28T12:00:00Z",
        actor_id="alice",
        action="rbac.tokens.own",
        resource_type="api_token",
        resource_id="tok-123",
        outcome="allow",
    )
    deny_entry = AuditLogEntry(
        event_id="evt-2",
        timestamp="not-a-timestamp",
        actor_id="bob",
        action="audit.read",
        resource_type="audit_log",
        resource_id="all",
        outcome="deny",
    )

    mapped_allow = rbac_entry_to_boundary_record(allow_entry)
    assert mapped_allow.authorization_verdict == "ALLOWED"
    assert mapped_allow.status_code == 200
    assert mapped_allow.target_boundary == "rbac:api_token"
    assert mapped_allow.caller_spiffe_id == "alice"

    mapped_deny = rbac_entry_to_boundary_record(deny_entry)
    assert mapped_deny.authorization_verdict == "DENIED"
    assert mapped_deny.status_code == 403

    assert load_dashboard_audit_records(None) == []
    fake_store = SimpleNamespace(
        list_audit_events=lambda limit=200: [allow_entry, deny_entry]
    )
    loaded = load_dashboard_audit_records(SimpleNamespace(rbac_store=fake_store))
    assert [r.audit_id for r in loaded] == ["evt-1", "evt-2"]
