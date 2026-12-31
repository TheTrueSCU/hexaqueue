"""Hermetic unit tests for GcpImageRegistryAdapter."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from hexaqueue_core.adapters.images.gcp import (
    GcpImageRegistryAdapter,
    parse_gcp_image_record,
)
from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.images import (
    ImageArch,
    ImageBuildTrigger,
    ImageLifecycleState,
)


def test_parse_gcp_image_record_extracts_labels() -> None:
    """Parses full hq-* label metadata into a typed WorkerImageRecord."""
    payload = {
        "name": "hq-worker-a9d622d8c286-20261231-071830",
        "storageLocations": ["us-west4"],
        "creationTimestamp": "2026-12-30T23:23:50.152-08:00",
        "labels": {
            "hq-role": "worker",
            "hq-state": "candidate",
            "hq-trigger": "routine",
            "git-sha": "a9d622d8c286",
            "build-date": "20261231-071830",
            "trivy-status": "passed",
            "trivy-critical": "0",
            "trivy-high": "2",
        },
    }
    record = parse_gcp_image_record(payload)
    assert record.image_id == "hq-worker-a9d622d8c286-20261231-071830"
    assert record.csp == CspProvider.GCP
    assert record.region == "us-west4"
    assert record.arch == ImageArch.AMD64
    assert record.state == ImageLifecycleState.CANDIDATE
    assert record.trigger == ImageBuildTrigger.ROUTINE
    assert record.trivy_status == "passed"
    assert record.trivy_critical == 0
    assert record.trivy_high == 2


def test_list_images_parses_gcloud_json() -> None:
    """list_images parses gcloud JSON output into WorkerImageRecord objects."""
    adapter = GcpImageRegistryAdapter("hexaqueue-gcp-poc")
    mock_completed = MagicMock(
        stdout=json.dumps(
            [
                {
                    "name": "hq-worker-1",
                    "storageLocations": ["us-west4"],
                    "labels": {"hq-state": "active", "hq-role": "worker"},
                }
            ]
        )
    )
    with patch("subprocess.run", return_value=mock_completed) as mock_run:
        records = adapter.list_images(role="worker")
    assert len(records) == 1
    assert records[0].image_id == "hq-worker-1"
    assert records[0].state == ImageLifecycleState.ACTIVE
    assert mock_run.call_args.args[0][0] == "gcloud"


def test_set_image_state_invokes_update_labels() -> None:
    """set_image_state calls gcloud compute images update --update-labels."""
    adapter = GcpImageRegistryAdapter("hexaqueue-gcp-poc")
    with patch("subprocess.run", return_value=MagicMock(stdout="")) as mock_run:
        adapter.set_image_state("hq-worker-1", ImageLifecycleState.ACTIVE)
    cmd = mock_run.call_args.args[0]
    assert "update" in cmd
    assert "--update-labels=hq-state=active" in cmd


def test_run_gcloud_wraps_subprocess_error() -> None:
    """Subprocess errors are surfaced cleanly as RuntimeError."""
    adapter = GcpImageRegistryAdapter("hexaqueue-gcp-poc")
    with (
        patch(
            "subprocess.run",
            side_effect=subprocess.CalledProcessError(1, ["gcloud"], stderr="boom"),
        ),
        pytest.raises(RuntimeError, match="gcloud command failed"),
    ):
        adapter.list_images()
