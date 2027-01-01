"""OCI Compute custom-image registry adapter (#504 Slice 3).

Notes/Architectural Intent:
    Mirrors ``GcpImageRegistryAdapter`` by shelling out to the official ``oci``
    CLI with explicit argument lists (never ``shell=True``) so the adapter
    reuses existing OCI CLI credentials without pulling heavy SDK imports into
    ``hexaqueue_cli``.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from typing import Any

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.images import (
    ImageArch,
    ImageBuildTrigger,
    ImageLifecycleState,
    WorkerImageRecord,
)
from hexaqueue_core.ports.images import ImageRegistryPort


def _safe_int(value: object, default: int = 0) -> int:
    """Parse a non-negative integer from an OCI freeform tag value."""
    try:
        parsed = int(str(value))
    except (TypeError, ValueError):
        return default
    return max(parsed, 0)


def parse_oci_image_record(
    payload: Mapping[str, Any],
    *,
    default_region: str = "us-phoenix-1",
) -> WorkerImageRecord:
    """Parse a single ``oci compute image list`` JSON entry.

    Args:
        payload: Deserialized JSON mapping for one OCI custom image.
        default_region: Fallback region when ``hq-region`` freeform tag is absent.

    Returns:
        Typed ``WorkerImageRecord`` derived from ``hq-*`` freeform tags.

    Notes/Architectural Intent:
        Uses the image OCID as ``image_id`` so pointers remain immutable even
        if display names are reused or inspected across compartments.
    """
    raw_tags = payload.get("freeform-tags") or {}
    tags: Mapping[str, Any] = raw_tags if isinstance(raw_tags, Mapping) else {}

    raw_state = str(tags.get("hq-state", "candidate")).lower()
    try:
        state = ImageLifecycleState(raw_state)
    except ValueError:
        state = ImageLifecycleState.CANDIDATE

    raw_trigger = str(tags.get("hq-trigger", "routine")).lower()
    try:
        trigger = ImageBuildTrigger(raw_trigger)
    except ValueError:
        trigger = ImageBuildTrigger.ROUTINE

    raw_arch = str(tags.get("hq-arch", "arm64")).lower()
    try:
        arch = ImageArch(raw_arch)
    except ValueError:
        arch = ImageArch.ARM64

    return WorkerImageRecord(
        image_id=str(payload.get("id") or payload.get("display-name") or ""),
        csp=CspProvider.OCI,
        region=str(tags.get("hq-region") or default_region),
        role=str(tags.get("hq-role", "worker")),
        arch=arch,
        state=state,
        trigger=trigger,
        git_sha=str(tags.get("git-sha", "")),
        build_date=str(tags.get("build-date") or payload.get("time-created") or ""),
        trivy_status=str(tags.get("trivy-status", "unknown")),
        trivy_critical=_safe_int(tags.get("trivy-critical")),
        trivy_high=_safe_int(tags.get("trivy-high")),
    )


class OciImageRegistryAdapter(ImageRegistryPort):
    """Manage Hexaqueue golden images in OCI Compute Custom Images.

    Args:
        compartment_ocid: OCI compartment OCID hosting custom images.
        region: Default OCI region identifier.
        timeout_seconds: Subprocess timeout for ``oci`` calls.
    """

    def __init__(
        self,
        compartment_ocid: str,
        *,
        region: str = "us-phoenix-1",
        timeout_seconds: int = 30,
    ) -> None:
        self._compartment_ocid = compartment_ocid
        self._region = region
        self._timeout_seconds = timeout_seconds

    def _run_oci(self, args: list[str]) -> str:
        """Execute an ``oci`` command without a shell and return stdout."""
        cmd = ["oci", *args]
        try:
            completed = subprocess.run(
                cmd,
                check=True,
                capture_output=True,
                text=True,
                timeout=self._timeout_seconds,
            )
        except (FileNotFoundError, subprocess.SubprocessError) as exc:
            msg = f"oci command failed ({' '.join(cmd)}): {exc}"
            raise RuntimeError(msg) from exc
        return completed.stdout

    def list_images(self, *, role: str = "worker") -> list[WorkerImageRecord]:
        """List OCI custom images labeled with ``hq-role=<role>``."""
        stdout = self._run_oci(
            [
                "compute",
                "image",
                "list",
                "--compartment-id",
                self._compartment_ocid,
                "--sort-by",
                "TIMECREATED",
                "--sort-order",
                "DESC",
                "--all",
            ]
        )
        parsed = json.loads(stdout or "{}")
        rows = parsed.get("data", []) if isinstance(parsed, Mapping) else parsed
        records: list[WorkerImageRecord] = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            tags = row.get("freeform-tags") or {}
            if isinstance(tags, Mapping) and tags.get("hq-role") == role:
                records.append(parse_oci_image_record(row, default_region=self._region))
        return records

    def set_image_state(
        self,
        image_id: str,
        state: ImageLifecycleState,
    ) -> None:
        """Update the ``hq-state`` freeform tag on an OCI custom image."""
        raw = self._run_oci(["compute", "image", "get", "--image-id", image_id])
        parsed = json.loads(raw or "{}")
        data = parsed.get("data", {}) if isinstance(parsed, Mapping) else {}
        existing_tags = data.get("freeform-tags") or {}
        updated_tags = dict(existing_tags) if isinstance(existing_tags, Mapping) else {}
        updated_tags["hq-state"] = state.value
        self._run_oci(
            [
                "compute",
                "image",
                "update",
                "--image-id",
                image_id,
                "--freeform-tags",
                json.dumps(updated_tags),
                "--force",
            ]
        )


__all__ = [
    "OciImageRegistryAdapter",
    "parse_oci_image_record",
]
