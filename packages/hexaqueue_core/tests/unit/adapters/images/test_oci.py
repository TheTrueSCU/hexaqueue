"""Hermetic unit tests for OciImageRegistryAdapter (#504 Slice 3)."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from hexaqueue_core.adapters.images.oci import (
    OciImageRegistryAdapter,
    parse_oci_image_record,
)
from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.images import (
    ImageArch,
    ImageBuildTrigger,
    ImageLifecycleState,
)


def test_parse_oci_image_record_extracts_freeform_tags() -> None:
    """Parses full hq-* freeform tags into a typed WorkerImageRecord."""
    payload = {
        "id": "ocid1.image.oc1.phx.example1",
        "display-name": "hq-worker-arm64-646473c-20261231",
        "time-created": "2026-12-31T20:00:00Z",
        "freeform-tags": {
            "hq-role": "worker",
            "hq-state": "candidate",
            "hq-trigger": "routine",
            "hq-arch": "arm64",
            "hq-region": "us-phoenix-1",
            "git-sha": "646473c",
            "build-date": "20261231-200000",
            "trivy-status": "passed",
            "trivy-critical": "0",
            "trivy-high": "1",
        },
    }
    record = parse_oci_image_record(payload)
    assert record.image_id == "ocid1.image.oc1.phx.example1"
    assert record.csp == CspProvider.OCI
    assert record.region == "us-phoenix-1"
    assert record.arch == ImageArch.ARM64
    assert record.state == ImageLifecycleState.CANDIDATE
    assert record.trigger == ImageBuildTrigger.ROUTINE
    assert record.trivy_status == "passed"
    assert record.trivy_critical == 0
    assert record.trivy_high == 1


def test_list_images_filters_by_hq_role() -> None:
    """list_images returns only images tagged with the requested hq-role."""
    adapter = OciImageRegistryAdapter("ocid1.compartment.oc1..example")
    mock_completed = MagicMock(
        stdout=json.dumps(
            {
                "data": [
                    {
                        "id": "ocid1.image.worker",
                        "freeform-tags": {"hq-role": "worker", "hq-state": "active"},
                    },
                    {
                        "id": "ocid1.image.other",
                        "freeform-tags": {"hq-role": "controller"},
                    },
                ]
            }
        )
    )
    with patch("subprocess.run", return_value=mock_completed) as mock_run:
        records = adapter.list_images(role="worker")
    assert [r.image_id for r in records] == ["ocid1.image.worker"]
    assert records[0].state == ImageLifecycleState.ACTIVE
    assert mock_run.call_args.args[0][0] == "oci"


def test_set_image_state_merges_existing_freeform_tags() -> None:
    """set_image_state preserves unrelated freeform tags when updating hq-state."""
    adapter = OciImageRegistryAdapter("ocid1.compartment.oc1..example")
    get_resp = MagicMock(
        stdout=json.dumps(
            {
                "data": {
                    "freeform-tags": {
                        "hq-role": "worker",
                        "hq-state": "candidate",
                        "git-sha": "abc123",
                    }
                }
            }
        )
    )
    update_resp = MagicMock(stdout="{}")
    with patch("subprocess.run", side_effect=[get_resp, update_resp]) as mock_run:
        adapter.set_image_state("ocid1.image.worker", ImageLifecycleState.ACTIVE)
    update_cmd = mock_run.call_args_list[1].args[0]
    tags_arg = update_cmd[update_cmd.index("--freeform-tags") + 1]
    assert json.loads(tags_arg) == {
        "hq-role": "worker",
        "hq-state": "active",
        "git-sha": "abc123",
    }


def test_run_oci_wraps_subprocess_error() -> None:
    """Subprocess errors are surfaced cleanly as RuntimeError."""
    adapter = OciImageRegistryAdapter("ocid1.compartment.oc1..example")
    with (
        patch(
            "subprocess.run",
            side_effect=subprocess.CalledProcessError(1, ["oci"], stderr="boom"),
        ),
        pytest.raises(RuntimeError, match="oci command failed"),
    ):
        adapter.list_images()
