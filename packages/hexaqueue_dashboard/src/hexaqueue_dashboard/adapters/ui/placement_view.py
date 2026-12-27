"""Normalized job placement explanation view helpers and NiceGUI card (#315).

Notes/Architectural Intent:
    Renders the server-produced ``JobPlacementExplanation`` DTO identically
    without duplicating reason-code logic on the client. Native CSP identifiers
    (provider, region, availability domain, instance ID, subnet ID) are only
    shown inside an explicit expansion when ``explanation.native_detail`` is
    populated by a privileged ``csp.inspect_native`` caller.
"""

from __future__ import annotations

from typing import Any

from hexaqueue_core.domain.placement_explanation import JobPlacementExplanation


def format_placement_summary_rows(
    explanation: JobPlacementExplanation,
) -> list[tuple[str, str]]:
    """Build normalized label/value rows for a placement explanation card.

    Args:
        explanation: Server-produced ``JobPlacementExplanation`` DTO.

    Returns:
        Ordered list of ``(label, value)`` string tuples containing no raw CSP
        identifiers.
    """
    status_label = "Waiting" if explanation.is_pending else "Placed"
    return [
        ("Status", status_label),
        ("Pool", explanation.pool_label),
        ("Profile", explanation.resource_profile),
        ("Queue Tier", explanation.queue_tier),
        ("Preemptible", "Yes" if explanation.preemptible else "No"),
        ("Reason Code", str(explanation.reason_code)),
    ]


def format_native_placement_rows(
    explanation: JobPlacementExplanation,
) -> list[tuple[str, str]]:
    """Build privileged CSP-native metadata rows when present.

    Args:
        explanation: Server-produced ``JobPlacementExplanation`` DTO.

    Returns:
        Ordered list of ``(label, value)`` tuples, or an empty list when
        ``native_detail`` is ``None`` (normalized view).
    """
    native = explanation.native_detail
    if native is None:
        return []
    candidates = [
        ("Provider", native.provider),
        ("Region", native.region),
        ("Availability Domain", native.availability_domain),
        ("Instance ID", native.instance_id),
        ("Subnet ID", native.subnet_id),
    ]
    return [(label, value) for label, value in candidates if value]


def render_placement_explanation_card(
    ui: Any,
    explanation: JobPlacementExplanation,
) -> None:
    """Render an accessible NiceGUI card displaying a job's placement explanation.

    Args:
        ui: NiceGUI ``ui`` module (injected for hermetic unit testing).
        explanation: Server-produced ``JobPlacementExplanation`` DTO.
    """
    heading = (
        "Where this job is waiting" if explanation.is_pending else "Where this job ran"
    )
    with ui.card().classes("w-full gap-2"):
        ui.label(heading).classes("text-subtitle1 font-bold")
        ui.label(explanation.explanation).classes("text-body2")
        for label, value in format_placement_summary_rows(explanation):
            with ui.row().classes("gap-2 text-caption"):
                ui.label(f"{label}:").classes("font-medium")
                ui.label(value)
        native_rows = format_native_placement_rows(explanation)
        if native_rows:
            with ui.expansion("Native cloud details"):
                for label, value in native_rows:
                    with ui.row().classes("gap-2 text-caption"):
                        ui.label(f"{label}:").classes("font-medium")
                        ui.label(value)


__all__ = [
    "format_native_placement_rows",
    "format_placement_summary_rows",
    "render_placement_explanation_card",
]
