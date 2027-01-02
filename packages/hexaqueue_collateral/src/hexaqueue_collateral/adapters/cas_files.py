"""Atomic CAS file promotion and sidecar metadata helpers.

Notes/Architectural Intent:
    Centralizes pure filesystem and metadata serialization helpers for
    ``LocalCollateralService`` so atomic promotion (temp-file + ``Path.replace``
    with failure cleanup) and sidecar reads/writes remain reusable and testable
    outside the service façade.
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralKind,
    CollateralState,
    CollateralTier,
)


def atomic_promote_file(staged_path: Path, active_path: Path) -> None:
    """Atomically promote a staged collateral file into CAS active storage.

    Args:
        staged_path: Verified source file path in staging storage.
        active_path: Content-addressed destination path in active CAS storage.

    Raises:
        OSError: If copying or replacing the destination file fails.

    Notes/Architectural Intent:
        Copies to a hidden temp file in the destination directory and swaps it
        into place via ``Path.replace`` so concurrent readers never observe a
        partially written archive. Removes the temp file on any interruption.
    """
    active_path.parent.mkdir(parents=True, exist_ok=True)
    if active_path.exists():
        return
    tmp_path = active_path.parent / f".{active_path.name}.{uuid4().hex}.tmp"
    try:
        shutil.copy2(staged_path, tmp_path)
        tmp_path.replace(active_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def sidecar_path(active_file: Path) -> Path:
    """Return the sidecar metadata path for a CAS artifact.

    Args:
        active_file: Path to the active CAS payload file.

    Returns:
        Path to the companion ``<filename>.meta.json`` file.

    Notes/Architectural Intent:
        Keeps metadata adjacent to the content-addressed payload for restart
        hydration without requiring an external database scan.
    """
    return active_file.with_name(f"{active_file.name}.meta.json")


def write_cas_sidecar(bundle: CollateralBundle) -> None:
    """Best-effort atomic sidecar write preserving owner, job_id, and timestamps.

    Args:
        bundle: Approved collateral bundle whose metadata should be persisted.

    Notes/Architectural Intent:
        Uses atomic temp-file replacement and cleans up on ``OSError`` so a
        failed metadata write never corrupts existing sidecars.
    """
    if bundle.state != CollateralState.APPROVED or not bundle.active_uri:
        return
    active_file = Path(bundle.active_uri)
    if not active_file.parent.is_dir():
        return
    payload = {
        "id": bundle.id,
        "job_id": bundle.job_id,
        "owner": bundle.owner,
        "filename": bundle.filename,
        "sha256_checksum": bundle.sha256_checksum,
        "kind": str(bundle.kind),
        "tier": str(bundle.tier),
        "ttl_seconds": bundle.ttl_seconds,
        "created_at": bundle.created_at.isoformat(),
        "updated_at": bundle.updated_at.isoformat(),
        "last_accessed_at": bundle.last_accessed_at.isoformat(),
    }
    target = sidecar_path(active_file)
    tmp_path = target.with_suffix(".json.tmp")
    try:
        tmp_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        tmp_path.replace(target)
    except OSError:
        tmp_path.unlink(missing_ok=True)


def read_cas_sidecar(active_file: Path) -> dict[str, Any]:
    """Load sidecar metadata dict if present and valid JSON.

    Args:
        active_file: Path to the active CAS payload file.

    Returns:
        Parsed metadata dictionary, or an empty dict if missing or malformed.

    Notes/Architectural Intent:
        Degrades gracefully on missing or corrupted sidecars so disk hydration
        still recovers the underlying verified CAS payload.
    """
    target = sidecar_path(active_file)
    if not target.is_file():
        return {}
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}


def parse_iso_dt(raw: Any, fallback: datetime) -> datetime:
    """Parse an ISO-8601 timestamp string or datetime into UTC.

    Args:
        raw: Raw timestamp value from sidecar metadata.
        fallback: UTC datetime returned when ``raw`` is missing or unparseable.

    Returns:
        Timezone-aware UTC datetime.

    Notes/Architectural Intent:
        Normalizes naive timestamps to UTC so TTL eviction math never mixes
        aware and naive datetimes.
    """
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=UTC)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            return fallback
    return fallback


def coerce_kind_tier_ttl(
    meta: dict[str, Any],
) -> tuple[CollateralKind, CollateralTier, int | None]:
    """Parse optional kind, tier, and positive TTL fields from sidecar metadata.

    Args:
        meta: Sidecar metadata dictionary.

    Returns:
        Tuple of ``(CollateralKind, CollateralTier, ttl_seconds | None)``.

    Notes/Architectural Intent:
        Falls back to conservative defaults (``BUNDLE``, ``TEMPORARY``, ``None``)
        when metadata fields are absent or invalid.
    """
    kind_raw = meta.get("kind")
    tier_raw = meta.get("tier")
    try:
        kind = CollateralKind(kind_raw) if kind_raw else CollateralKind.BUNDLE
    except ValueError:
        kind = CollateralKind.BUNDLE
    try:
        tier = CollateralTier(tier_raw) if tier_raw else CollateralTier.TEMPORARY
    except ValueError:
        tier = CollateralTier.TEMPORARY
    ttl_raw = meta.get("ttl_seconds")
    ttl_seconds = int(ttl_raw) if isinstance(ttl_raw, int) and ttl_raw > 0 else None
    return kind, tier, ttl_seconds


__all__ = [
    "atomic_promote_file",
    "coerce_kind_tier_ttl",
    "parse_iso_dt",
    "read_cas_sidecar",
    "sidecar_path",
    "write_cas_sidecar",
]
