"""Worker golden image inventory and admin promotion view helpers (#504).

Notes/Architectural Intent:
    Follows the same pure-helper + injectable-NiceGUI-module pattern as
    ``audit_view.py`` so row shaping, pin-aware state resolution, filtering,
    and WCAG 2.1 AA rendering remain hermetically testable without a browser.
    Promote and Rollback controls are only rendered when ``is_admin=True``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from hexaqueue_core.domain.images import ImageLifecycleState, WorkerImageRecord

IMAGE_STATE_BADGE_COLORS: dict[str, str] = {
    ImageLifecycleState.ACTIVE.value: "positive",
    ImageLifecycleState.PREVIOUS.value: "info",
    ImageLifecycleState.CANDIDATE.value: "primary",
    ImageLifecycleState.BLOCKED.value: "negative",
    ImageLifecycleState.BUILDING.value: "warning",
    ImageLifecycleState.PRUNED.value: "grey",
}

IMAGE_TABLE_COLUMNS: tuple[dict[str, Any], ...] = (
    {
        "name": "image_id",
        "label": "Image ID",
        "field": "image_id",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "csp_region",
        "label": "CSP / Region",
        "field": "csp_region",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "arch",
        "label": "Arch",
        "field": "arch",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "state",
        "label": "State",
        "field": "state",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "trigger",
        "label": "Trigger",
        "field": "trigger",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "git_sha",
        "label": "Git SHA",
        "field": "git_sha",
        "align": "left",
        "sortable": True,
    },
    {
        "name": "trivy",
        "label": "Trivy Summary",
        "field": "trivy",
        "align": "left",
        "sortable": False,
    },
    {
        "name": "build_date",
        "label": "Build Date (UTC)",
        "field": "build_date",
        "align": "left",
        "sortable": True,
    },
)


def resolve_effective_image_state(
    record: WorkerImageRecord,
    *,
    active_image_id: str | None = None,
    previous_image_id: str | None = None,
) -> str:
    """Resolve pin-aware display state for a worker golden image.

    Args:
        record: Cloud image metadata record.
        active_image_id: Authoritative active pinned image ID.
        previous_image_id: Authoritative previous rollback image ID.

    Returns:
        Lowercase lifecycle state string (``active``, ``previous``, etc.).
    """
    if active_image_id and record.image_id == active_image_id:
        return ImageLifecycleState.ACTIVE.value
    if previous_image_id and record.image_id == previous_image_id:
        return ImageLifecycleState.PREVIOUS.value
    return record.state.value


def filter_image_records(
    records: Sequence[WorkerImageRecord],
    *,
    query: str = "",
    csp: str | None = None,
    state: str | None = None,
    active_image_id: str | None = None,
    previous_image_id: str | None = None,
) -> list[WorkerImageRecord]:
    """Filter golden image records by search text, CSP, and effective state.

    Args:
        records: Sequence of ``WorkerImageRecord`` entries.
        query: Optional case-insensitive substring match against ID, SHA, region.
        csp: Optional cloud provider filter (e.g. ``"GCP"``).
        state: Optional effective lifecycle state filter.
        active_image_id: Authoritative active pin for effective state matching.
        previous_image_id: Authoritative rollback pin for effective state matching.

    Returns:
        Filtered list of ``WorkerImageRecord`` objects preserving input order.
    """
    q = query.strip().lower()
    csp_norm = csp.strip().upper() if csp else None
    state_norm = state.strip().lower() if state else None
    matched: list[WorkerImageRecord] = []

    for rec in records:
        if csp_norm and rec.csp.value.upper() != csp_norm:
            continue
        effective = resolve_effective_image_state(
            rec,
            active_image_id=active_image_id,
            previous_image_id=previous_image_id,
        )
        if state_norm and effective != state_norm:
            continue
        if q:
            haystack = f"{rec.image_id} {rec.git_sha} {rec.region} {rec.role}".lower()
            if q not in haystack:
                continue
        matched.append(rec)
    return matched


def build_image_rows(
    records: Sequence[WorkerImageRecord],
    *,
    active_image_id: str | None = None,
    previous_image_id: str | None = None,
    show_csp_details: bool = True,
) -> list[dict[str, Any]]:
    """Convert ``WorkerImageRecord`` items into NiceGUI table row dicts.

    Args:
        records: Sequence of golden image metadata records.
        active_image_id: Authoritative active pinned image ID.
        previous_image_id: Authoritative previous rollback image ID.
        show_csp_details: When ``False``, redact raw image IDs, CSP provider
            names, and regions.

    Returns:
        List of row dictionaries aligned with ``IMAGE_TABLE_COLUMNS``.
    """
    rows: list[dict[str, Any]] = []
    for idx, rec in enumerate(records):
        effective = resolve_effective_image_state(
            rec,
            active_image_id=active_image_id,
            previous_image_id=previous_image_id,
        )
        display_id = (
            rec.image_id if show_csp_details else f"image-{rec.arch.value}-{idx + 1}"
        )
        display_csp_region = (
            f"{rec.csp.value} / {rec.region}"
            if show_csp_details
            else "cloud / redacted"
        )
        rows.append(
            {
                "image_id": display_id,
                "csp_region": display_csp_region,
                "arch": rec.arch.value,
                "state": effective,
                "state_color": IMAGE_STATE_BADGE_COLORS.get(effective, "grey"),
                "trigger": rec.trigger.value,
                "git_sha": rec.git_sha or "-",
                "trivy": (
                    f"{rec.trivy_status} (c={rec.trivy_critical}, h={rec.trivy_high})"
                ),
                "build_date": rec.build_date or "-",
                "promotable": rec.is_promotable and rec.image_id != active_image_id,
            }
        )
    return rows


def render_images_section(
    ui_module: Any,
    records: Sequence[WorkerImageRecord],
    *,
    active_image_id: str | None = None,
    previous_image_id: str | None = None,
    is_admin: bool = False,
    show_csp_details: bool = True,
    on_promote: Callable[[str], Any] | None = None,
    on_rollback: Callable[[], Any] | None = None,
) -> None:
    """Render the Assets -> Images panel with accessible WCAG 2.1 AA markup.

    Args:
        ui_module: NiceGUI ``ui`` module (or compatible fake in unit tests).
        records: Golden image metadata records to display.
        active_image_id: Authoritative active pinned image ID.
        previous_image_id: Authoritative previous rollback image ID.
        is_admin: When ``True``, renders Promote and Rollback action controls.
        show_csp_details: When ``False``, redact raw image IDs, CSP names,
            and regions.
        on_promote: Optional callback invoked with ``image_id`` on Promote.
        on_rollback: Optional callback invoked on Rollback.
    """
    rows = build_image_rows(
        records,
        active_image_id=active_image_id,
        previous_image_id=previous_image_id,
        show_csp_details=show_csp_details,
    )
    active_label = (
        (active_image_id or "none")
        if show_csp_details
        else ("redacted" if active_image_id else "none")
    )
    prev_label = (
        (previous_image_id or "none")
        if show_csp_details
        else ("redacted" if previous_image_id else "none")
    )
    with ui_module.column().classes("w-full gap-3"):
        ui_module.label("Worker Golden Images").classes("text-lg font-semibold").props(
            "role=heading aria-level=2"
        )
        ui_module.label(
            f"Active: {active_label} | Previous (rollback): {prev_label}"
        ).classes("text-sm")
        ui_module.table(
            columns=list(IMAGE_TABLE_COLUMNS),
            rows=rows,
            row_key="image_id",
        ).classes("w-full").props('aria-label="Worker golden images inventory"')

        if is_admin:
            with ui_module.row().classes("gap-2"):
                promotable = [row for row in rows if row["promotable"]]
                if promotable and on_promote is not None:
                    first_id = str(promotable[0]["image_id"])
                    ui_module.button(
                        f"Promote {first_id}",
                        on_click=lambda img_id=first_id: on_promote(img_id),
                    ).props(
                        f'aria-label="Promote golden image {first_id}" color=primary'
                    )
                if previous_image_id and on_rollback is not None:
                    ui_module.button(
                        f"Rollback to {previous_image_id}",
                        on_click=on_rollback,
                    ).props(
                        f'aria-label="Rollback golden image to {previous_image_id}" '
                        "color=warning"
                    )


__all__ = [
    "build_image_rows",
    "filter_image_records",
    "IMAGE_STATE_BADGE_COLORS",
    "IMAGE_TABLE_COLUMNS",
    "render_images_section",
    "resolve_effective_image_state",
]
