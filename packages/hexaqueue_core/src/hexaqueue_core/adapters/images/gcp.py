"""GCP Compute Engine custom-image registry adapter (#504).

Notes/Architectural Intent:
    Shells out to the official ``gcloud`` CLI with explicit argument lists
    (never ``shell=True``) so the adapter reuses existing ADC / WIF credentials
    without adding heavy Compute Engine SDK dependencies to the CLI package.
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
    """Parse a non-negative integer from a GCP label value."""
    try:
        parsed = int(str(value))
    except (TypeError, ValueError):
        return default
    return max(parsed, 0)


def parse_gcp_image_record(payload: Mapping[str, Any]) -> WorkerImageRecord:
    """Parse a single ``gcloud compute images list --format=json`` entry.

    Args:
        payload: Deserialized JSON mapping for one Compute Engine custom image.

    Returns:
        Typed ``WorkerImageRecord`` derived from ``hq-*`` labels and metadata.

    Notes/Architectural Intent:
        Tolerates missing or legacy label values gracefully so manually
        created or older candidate images still display cleanly in tables.
    """
    labels = payload.get("labels") or {}
    if not isinstance(labels, Mapping):
        labels = {}
    storage_locations = payload.get("storageLocations") or []
    region = str(storage_locations[0]) if storage_locations else "unknown"

    raw_state = str(labels.get("hq-state", "candidate")).lower()
    try:
        state = ImageLifecycleState(raw_state)
    except ValueError:
        state = ImageLifecycleState.CANDIDATE

    raw_trigger = str(labels.get("hq-trigger", "routine")).lower()
    try:
        trigger = ImageBuildTrigger(raw_trigger)
    except ValueError:
        trigger = ImageBuildTrigger.ROUTINE

    raw_arch = str(labels.get("hq-arch", "amd64")).lower()
    try:
        arch = ImageArch(raw_arch)
    except ValueError:
        arch = ImageArch.AMD64

    return WorkerImageRecord(
        image_id=str(payload.get("name", "")),
        csp=CspProvider.GCP,
        region=region,
        role=str(labels.get("hq-role", "worker")),
        arch=arch,
        state=state,
        trigger=trigger,
        git_sha=str(labels.get("git-sha", "")),
        build_date=str(
            labels.get("build-date") or payload.get("creationTimestamp") or ""
        ),
        trivy_status=str(labels.get("trivy-status", "unknown")),
        trivy_critical=_safe_int(labels.get("trivy-critical")),
        trivy_high=_safe_int(labels.get("trivy-high")),
    )


class GcpImageRegistryAdapter(ImageRegistryPort):
    """Manage Hexaqueue golden images in GCP Compute Engine Custom Images.

    Args:
        project_id: GCP project ID hosting custom images.
        timeout_seconds: Subprocess timeout for ``gcloud`` calls.
    """

    def __init__(self, project_id: str, *, timeout_seconds: int = 30) -> None:
        self._project_id = project_id
        self._timeout_seconds = timeout_seconds

    def _run_gcloud(self, args: list[str]) -> str:
        """Execute a ``gcloud`` command without a shell and return stdout."""
        cmd = ["gcloud", *args]
        try:
            completed = subprocess.run(
                cmd,
                check=True,
                capture_output=True,
                text=True,
                timeout=self._timeout_seconds,
            )
        except (FileNotFoundError, subprocess.SubprocessError) as exc:
            msg = f"gcloud command failed ({' '.join(cmd)}): {exc}"
            raise RuntimeError(msg) from exc
        return completed.stdout

    def list_images(self, *, role: str = "worker") -> list[WorkerImageRecord]:
        """List Compute Engine custom images labeled with ``hq-role=<role>``."""
        stdout = self._run_gcloud(
            [
                "compute",
                "images",
                "list",
                f"--project={self._project_id}",
                f"--filter=labels.hq-role={role}",
                "--sort-by=~creationTimestamp",
                "--format=json(name,storageLocations,creationTimestamp,labels)",
            ]
        )
        rows = json.loads(stdout or "[]")
        return [parse_gcp_image_record(row) for row in rows if isinstance(row, Mapping)]

    def set_image_state(
        self,
        image_id: str,
        state: ImageLifecycleState,
    ) -> None:
        """Update the ``hq-state`` label on a Compute Engine custom image."""
        self._run_gcloud(
            [
                "compute",
                "images",
                "update",
                image_id,
                f"--project={self._project_id}",
                f"--update-labels=hq-state={state.value}",
            ]
        )


__all__ = [
    "GcpImageRegistryAdapter",
    "parse_gcp_image_record",
]
