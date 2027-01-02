"""Searchable Audit Trail and data-residency provenance view helpers (#234).

Notes/Architectural Intent:
    Follows the same pure-helper + injectable-NiceGUI-module pattern as
    ``placement_view.py`` so filtering, row shaping, residency formatting, and
    WCAG 2.1 AA rendering remain hermetically testable without a live browser.
    Residency metadata is only rendered when explicitly provided by a caller
    authorized for ``csp.inspect_native`` / ``audit.read``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from hexaqueue_core.domain.rbac import AuditLogEntry
from hexaqueue_core.domain.security import BoundaryAuditRecord

AUDIT_TABLE_COLUMNS: tuple[dict[str, Any], ...] = (
    {
        "name": "timestamp",
        "label": "Timestamp (UTC)",
        "field": "timestamp",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "action",
        "label": "Action",
        "field": "action",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "verdict",
        "label": "Verdict",
        "field": "verdict",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "actor",
        "label": "Actor",
        "field": "actor",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "boundary",
        "label": "Boundary",
        "field": "boundary",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "resource",
        "label": "Resource",
        "field": "resource",
        "align": "left",
        "sortable": False,
    },
    {
        "name": "status_code",
        "label": "Status",
        "field": "status_code",
        "align": "right",
        "sortable": True,
    },
)

__all__ = [
    "AUDIT_TABLE_COLUMNS",
    "build_audit_rows",
    "filter_audit_records",
    "format_residency_provenance_rows",
    "load_dashboard_audit_records",
    "rbac_entry_to_boundary_record",
    "render_audit_trail_section",
]


def rbac_entry_to_boundary_record(entry: AuditLogEntry) -> BoundaryAuditRecord:
    """Project an RBAC ``AuditLogEntry`` into a ``BoundaryAuditRecord`` row.

    Args:
        entry: Structured RBAC audit ledger record.

    Returns:
        Normalized ``BoundaryAuditRecord`` for unified dashboard display.
    """
    try:
        ts = datetime.fromisoformat(entry.timestamp.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
    except ValueError:
        ts = datetime.now(UTC)
    verdict = "ALLOWED" if entry.outcome == "allow" else "DENIED"
    return BoundaryAuditRecord(
        audit_id=entry.event_id,
        timestamp_utc=ts,
        action=entry.action,
        authorization_verdict=verdict,
        caller_spiffe_id=entry.actor_id,
        target_boundary=f"rbac:{entry.resource_type}",
        target_resource_id=entry.resource_id,
        status_code=200 if entry.outcome == "allow" else 403,
    )


def load_dashboard_audit_records(
    auth_manager: Any | None,
    *,
    limit: int = 200,
) -> list[BoundaryAuditRecord]:
    """Load persisted RBAC audit entries from ``auth_manager.rbac_store``.

    Args:
        auth_manager: Optional ``DashboardAuthManager`` exposing ``rbac_store``.
        limit: Maximum number of audit entries to retrieve.

    Returns:
        List of ``BoundaryAuditRecord`` rows ordered newest-first, or ``[]``
        when no backing store is available.
    """
    store = getattr(auth_manager, "rbac_store", None)
    list_fn = getattr(store, "list_audit_events", None)
    if not callable(list_fn):
        return []
    entries = list_fn(limit=limit)
    return [rbac_entry_to_boundary_record(entry) for entry in entries]


def filter_audit_records(
    records: Sequence[BoundaryAuditRecord],
    *,
    query: str = "",
    action: str | None = None,
    verdict: str | None = None,
) -> list[BoundaryAuditRecord]:
    """Filter boundary audit records by text search, action, and verdict.

    Args:
        records: Sequence of ``BoundaryAuditRecord`` items.
        query: Optional case-insensitive substring match against action, actor,
            target boundary, or target resource ID.
        action: Optional exact action name filter (ignored if ``"ALL"`` or empty).
        verdict: Optional exact verdict filter (``"ALLOWED"`` or ``"DENIED"``;
            ignored if ``"ALL"`` or empty).

    Returns:
        Filtered list of ``BoundaryAuditRecord`` entries preserving input order.
    """
    needle = query.strip().lower()
    action_filter = (action or "").strip()
    verdict_filter = (verdict or "").strip().upper()

    result: list[BoundaryAuditRecord] = []
    for record in records:
        if action_filter and action_filter != "ALL" and record.action != action_filter:
            continue
        if (
            verdict_filter
            and verdict_filter != "ALL"
            and record.authorization_verdict.upper() != verdict_filter
        ):
            continue
        if needle:
            haystack = " ".join(
                [
                    record.action,
                    record.caller_spiffe_id or "",
                    record.target_boundary,
                    record.target_resource_id,
                    record.authorization_verdict,
                ]
            ).lower()
            if needle not in haystack:
                continue
        result.append(record)
    return result


def build_audit_rows(
    records: Sequence[BoundaryAuditRecord],
) -> list[dict[str, Any]]:
    """Transform ``BoundaryAuditRecord`` items into NiceGUI table row dicts.

    Args:
        records: Sequence of ``BoundaryAuditRecord`` items.

    Returns:
        List of flat dictionaries keyed to ``AUDIT_TABLE_COLUMNS``.
    """
    return [
        {
            "audit_id": record.audit_id,
            "timestamp": record.timestamp_utc.isoformat(),
            "action": record.action,
            "verdict": record.authorization_verdict,
            "actor": record.caller_spiffe_id or "anonymous",
            "boundary": record.target_boundary,
            "resource": record.target_resource_id,
            "status_code": (
                str(record.status_code) if record.status_code is not None else "—"
            ),
        }
        for record in records
    ]


def format_residency_provenance_rows(
    residency: Mapping[str, str | None] | None,
) -> list[tuple[str, str]]:
    """Format privileged cloud data-residency provenance key/value rows.

    Args:
        residency: Optional mapping with keys such as ``provider``, ``region``,
            ``availability_domain``, ``vpc_id``, and ``subnet_id``.

    Returns:
        Ordered list of ``(label, value)`` tuples omitting blank/None values.
    """
    if not residency:
        return []
    ordered_fields = (
        ("provider", "Cloud Provider"),
        ("region", "Region"),
        ("availability_domain", "Availability Domain"),
        ("vpc_id", "VPC / VCN"),
        ("subnet_id", "Subnet"),
    )
    rows: list[tuple[str, str]] = []
    for key, label in ordered_fields:
        value = residency.get(key)
        if value and value.strip():
            rows.append((label, value.strip()))
    return rows


def render_audit_trail_section(
    ui: Any,
    records: Sequence[BoundaryAuditRecord],
    *,
    residency: Mapping[str, str | None] | None = None,
    search_query: str = "",
    verdict_filter: str = "ALL",
) -> None:
    """Render an accessible NiceGUI Audit Trail and residency provenance section.

    Args:
        ui: NiceGUI ``ui`` module (injected for hermetic unit testing).
        records: Audit records fetched from ``GET /v1/audit``.
        residency: Optional privileged data-residency metadata mapping.
        search_query: Initial search query text.
        verdict_filter: Initial verdict filter (``"ALL"``, ``"ALLOWED"``, ``"DENIED"``).

    Returns:
        None.
    """
    filtered = filter_audit_records(records, query=search_query, verdict=verdict_filter)
    rows = build_audit_rows(filtered)

    with ui.card().classes("w-full gap-3"):
        ui.label("Audit Trail").classes("text-h6 font-bold")
        residency_rows = format_residency_provenance_rows(residency)
        if residency_rows:
            with ui.expansion("Data residency & execution provenance"):
                for label, value in residency_rows:
                    with ui.row().classes("gap-2 text-caption"):
                        ui.label(f"{label}:").classes("font-medium")
                        ui.label(value)

        with ui.row().classes("w-full items-center gap-3"):
            ui.input(
                label="Search audit events",
                value=search_query,
                placeholder="Filter by action, actor, boundary, or resource",
            ).props('aria-label="Search audit events" clearable').classes("flex-1")
            ui.select(
                options=["ALL", "ALLOWED", "DENIED"],
                value=verdict_filter,
                label="Verdict",
            ).props('aria-label="Filter by authorization verdict"').classes("w-40")

        if not rows:
            ui.label("No audit events match the current filters.").classes(
                "text-body2 text-grey-7"
            )
            return

        ui.table(
            columns=list(AUDIT_TABLE_COLUMNS),
            rows=rows,
            row_key="audit_id",
        ).classes("w-full")
