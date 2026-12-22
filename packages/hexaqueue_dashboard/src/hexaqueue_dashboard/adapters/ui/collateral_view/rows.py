"""Collateral table column definitions and row-building helpers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from hexastack_auth.domain.models import Identity

from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralState,
    CollateralTier,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState

_SCAN_BADGE_COLORS: dict[CollateralState, str] = {
    CollateralState.REGISTERED: "grey",
    CollateralState.UPLOADED: "info",
    CollateralState.SCANNING: "warning",
    CollateralState.APPROVED: "positive",
    CollateralState.QUARANTINED: "negative",
    CollateralState.REJECTED: "negative",
}

_SCAN_BADGE_BG: dict[CollateralState, str] = {
    CollateralState.REGISTERED: "#374151",
    CollateralState.UPLOADED: "#1d4ed8",
    CollateralState.SCANNING: "#a16207",
    CollateralState.APPROVED: "#15803d",
    CollateralState.QUARANTINED: "#b91c1c",
    CollateralState.REJECTED: "#991b1b",
}

_TIER_BADGE_BG: dict[CollateralTier, str] = {
    CollateralTier.PERMANENT: "#1d4ed8",
    CollateralTier.TEMPORARY: "#4b5563",
}

COLLATERAL_TABLE_COLUMNS: list[dict[str, object]] = [
    {
        "name": "filename",
        "label": "Filename",
        "field": "filename",
        "sortable": True,
        "align": "left",
    },
    {
        "name": "kind_tier",
        "label": "Kind / Tier",
        "field": "kind_tier",
        "sortable": True,
        "align": "center",
    },
    {
        "name": "state",
        "label": "Scan Status",
        "field": "state",
        "sortable": True,
        "align": "center",
    },
    {
        "name": "owner",
        "label": "Owner",
        "field": "owner",
        "sortable": True,
        "align": "left",
    },
    {
        "name": "usage_display",
        "label": "Active Usage",
        "field": "usage_display",
        "sortable": True,
        "align": "left",
    },
    {
        "name": "ttl_remaining",
        "label": "TTL",
        "field": "ttl_remaining",
        "sortable": True,
        "align": "left",
    },
    {
        "name": "auto_removal",
        "label": "Auto-Removal",
        "field": "auto_removal",
        "sortable": True,
        "align": "left",
    },
    {
        "name": "actions",
        "label": "Actions",
        "field": "actions",
        "sortable": False,
        "align": "right",
    },
]

_ADMIN_WORKER_CACHE_COLUMN: dict[str, object] = {
    "name": "worker_caches",
    "label": "Worker Caches",
    "field": "worker_caches",
    "sortable": True,
    "align": "left",
}


def compute_remaining_ttl_display(
    bundle: CollateralBundle,
    *,
    now: datetime | None = None,
    default_ttl_seconds: int | None = 86400,
) -> str:
    """Format remaining TTL countdown label for a collateral bundle.

    Args:
        bundle: Target CollateralBundle domain model.
        now: Optional reference UTC timestamp (defaults to ``datetime.now(UTC)``).
        default_ttl_seconds: Optional server default TTL for temporary bundles
            without an explicit per-bundle ``ttl_seconds``.

    Returns:
        Human-readable remaining TTL label (e.g. ``'Permanent'``, ``'18h 12m'``,
        ``'42m'``, ``'Expired'``, or ``'Default'``).
    """
    if bundle.tier == CollateralTier.PERMANENT:
        return "Permanent"
    effective_ttl = (
        bundle.ttl_seconds if bundle.ttl_seconds is not None else default_ttl_seconds
    )
    if effective_ttl is None:
        return "Default"
    ref_now = now or datetime.now(UTC)
    expires_at = bundle.last_accessed_at + timedelta(seconds=effective_ttl)
    remaining = (expires_at - ref_now).total_seconds()
    if remaining <= 0:
        return "Expired"
    total_mins = int(remaining // 60)
    if total_mins >= 1440:
        days, rem_mins = divmod(total_mins, 1440)
        return f"{days}d {rem_mins // 60}h"
    if total_mins >= 60:
        hours, mins = divmod(total_mins, 60)
        return f"{hours}h {mins}m"
    if total_mins >= 1:
        return f"{total_mins}m"
    return f"{int(remaining)}s"


def _format_bytes_human(num_bytes: int) -> str:
    """Format byte count into a compact human-readable string."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    if num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"


def compute_auto_removal_display(bundle: CollateralBundle) -> str:
    """Format scheduled auto-removal / TTL retention label for a bundle.

    Args:
        bundle: Target CollateralBundle domain model.

    Returns:
        Human-readable retention or scheduled eviction timestamp string.
    """
    if bundle.tier == CollateralTier.PERMANENT:
        return "Never (Permanent)"
    if bundle.ttl_seconds is not None:
        expires_at = bundle.last_accessed_at + timedelta(seconds=bundle.ttl_seconds)
        return expires_at.strftime("%Y-%m-%d %H:%M UTC")
    return "LRU / Default TTL"


def find_worker_cache_nodes(
    sha256_checksum: str,
    nodes: Sequence[Any],
) -> list[str]:
    """Identify worker nodes holding a cached copy of a CAS digest.

    Args:
        sha256_checksum: 64-char hex SHA-256 checksum of the collateral bundle.
        nodes: Active worker telemetry or ComputeNodeProfile snapshots.

    Returns:
        Sorted list of worker/node IDs whose ``cached_collateral_hashes``
        contains ``sha256_checksum``.
    """
    matched: list[str] = []
    for node in nodes:
        hashes = getattr(node, "cached_collateral_hashes", ()) or ()
        if sha256_checksum in hashes:
            ident = getattr(node, "worker_id", None) or getattr(node, "node_id", "")
            if ident:
                matched.append(str(ident))
    return sorted(matched)


def _active_jobs_for_bundle(bundle_id: str, jobs: list[JobSpec]) -> list[str]:
    """Return IDs of non-terminal jobs referencing ``bundle_id``."""
    return [
        job.id
        for job in jobs
        if job.status.state is not JobState.DONE and bundle_id in job.collateral_ids
    ]


def _can_delete_row(row: dict[str, Any], identity: Identity, is_admin: bool) -> bool:
    """Determine whether the caller is authorized to delete a collateral row."""
    if is_admin:
        return True
    return (
        row["owner"] == identity.user_id
        and row["tier"] == CollateralTier.TEMPORARY.value
    )


def build_collateral_rows(
    bundles: list[CollateralBundle],
    jobs: list[JobSpec],
    nodes: Sequence[Any],
    *,
    is_admin: bool,
    identity: Identity | None = None,
    default_ttl_seconds: int | None = 86400,
) -> list[dict[str, Any]]:
    """Transform collateral bundles into view-ready `ui.table` row dictionaries.

    Args:
        bundles: CollateralBundle instances authorized for the caller.
        jobs: Cluster JobSpec records for active-job reference checks.
        nodes: Active worker telemetry pulses for CAS cache cross-referencing.
        is_admin: Whether the caller has administrative visibility.
        identity: Optional caller Identity for per-row delete permission flags.
        default_ttl_seconds: Optional server default TTL for temporary bundles
            without an explicit per-bundle ``ttl_seconds``.

    Returns:
        List of row dictionaries containing metadata, scan/quarantine status,
        combined Kind/Tier sort key, active job usage, retention display,
        newline-separated worker cache lists, badge colors, and RBAC flags.
    """
    rows: list[dict[str, Any]] = []
    for bundle in bundles:
        active_job_ids = sorted(_active_jobs_for_bundle(bundle.id, jobs))
        in_use = bundle.active_pin_count > 0 or len(active_job_ids) > 0
        cached_nodes = (
            find_worker_cache_nodes(bundle.sha256_checksum, nodes) if is_admin else []
        )
        verdict = (
            bundle.quarantine_reason
            if is_admin and bundle.quarantine_reason
            else bundle.state.value
        )
        usage_display = (
            "\n".join(active_job_ids)
            if active_job_ids
            else f"{bundle.active_pin_count} pin(s)"
        )
        row: dict[str, Any] = {
            "id": bundle.id,
            "filename": bundle.filename,
            "kind": bundle.kind.value,
            "tier": bundle.tier.value,
            "kind_tier": f"{bundle.tier.value} / {bundle.kind.value}",
            "tier_bg": _TIER_BADGE_BG.get(bundle.tier, "#4b5563"),
            "owner": bundle.owner,
            "state": bundle.state.value,
            "badge_color": _SCAN_BADGE_COLORS.get(bundle.state, "grey"),
            "badge_bg": _SCAN_BADGE_BG.get(bundle.state, "#374151"),
            "verdict": verdict,
            "has_verdict_detail": bool(is_admin and verdict != bundle.state.value),
            "active_job_ids": active_job_ids,
            "active_pin_count": bundle.active_pin_count,
            "usage_display": usage_display,
            "in_use": in_use,
            "ttl_remaining": compute_remaining_ttl_display(
                bundle, default_ttl_seconds=default_ttl_seconds
            ),
            "auto_removal": compute_auto_removal_display(bundle),
            "worker_caches": ", ".join(cached_nodes) if cached_nodes else "None",
            "worker_caches_multiline": (
                "\n".join(cached_nodes) if cached_nodes else "None"
            ),
            "cached_node_count": len(cached_nodes),
            "size_bytes": bundle.size_bytes,
            "size_display": _format_bytes_human(bundle.size_bytes),
            "sha256_checksum": bundle.sha256_checksum,
            "sha256_short": bundle.sha256_checksum[:12],
            "can_promote": bool(is_admin and bundle.tier == CollateralTier.TEMPORARY),
            "can_delete": (
                _can_delete_row(
                    {"owner": bundle.owner, "tier": bundle.tier.value},
                    identity,
                    is_admin,
                )
                if identity is not None
                else is_admin
            ),
        }
        rows.append(row)
    return rows


def filter_purgeable_selected_rows(
    selected_rows: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Filter selected table rows to bundles eligible for deletion."""
    return [
        dict(r)
        for r in selected_rows
        if bool(r.get("can_delete")) and not bool(r.get("in_use"))
    ]


__all__ = [
    "_ADMIN_WORKER_CACHE_COLUMN",
    "_format_bytes_human",
    "_SCAN_BADGE_BG",
    "_TIER_BADGE_BG",
    "build_collateral_rows",
    "COLLATERAL_TABLE_COLUMNS",
    "compute_auto_removal_display",
    "compute_remaining_ttl_display",
    "filter_purgeable_selected_rows",
    "find_worker_cache_nodes",
]
