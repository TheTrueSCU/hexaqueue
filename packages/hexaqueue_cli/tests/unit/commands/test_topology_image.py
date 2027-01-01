"""Hermetic CLI unit tests for ``hq topology image {list,promote,rollback}``."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml
from typer.testing import CliRunner

from hexaqueue_cli.commands.topology import app as topology_app
from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.images import (
    ImageLifecycleState,
    WorkerImageRecord,
)

runner = CliRunner()


def _write_pointer_file(
    tmp_path: Path,
    *,
    active: str | None = "img-1",
    previous: str | None = None,
) -> Path:
    pointer_file = tmp_path / "worker-images.yaml"
    pointer_file.write_text(
        yaml.safe_dump(
            {
                "version": "1",
                "pointers": {
                    "gcp:us-west4:worker:amd64": {
                        "csp": "GCP",
                        "region": "us-west4",
                        "role": "worker",
                        "arch": "amd64",
                        "active_image_id": active,
                        "previous_image_id": previous,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return pointer_file


def test_list_shows_pinned_pointer_without_project(tmp_path: Path) -> None:
    """list displays pinned active/previous IDs from YAML without cloud calls."""
    pointer_file = _write_pointer_file(tmp_path, active="img-2", previous="img-1")
    result = runner.invoke(
        topology_app,
        ["image", "list", "--pointer-file", str(pointer_file)],
    )
    assert result.exit_code == 0
    assert "img-2" in result.output
    assert "img-1" in result.output


def test_promote_and_rollback_rotate_pointer_file(tmp_path: Path) -> None:
    """promote rotates active -> previous and rollback swaps them back."""
    pointer_file = _write_pointer_file(tmp_path, active="img-1", previous=None)
    promote_res = runner.invoke(
        topology_app,
        [
            "image",
            "promote",
            "--image",
            "img-2",
            "--actor",
            "admin@example.com",
            "--pointer-file",
            str(pointer_file),
        ],
    )
    assert promote_res.exit_code == 0
    data = yaml.safe_load(pointer_file.read_text(encoding="utf-8"))
    ptr = data["pointers"]["gcp:us-west4:worker:amd64"]
    assert ptr["active_image_id"] == "img-2"
    assert ptr["previous_image_id"] == "img-1"

    rollback_res = runner.invoke(
        topology_app,
        [
            "image",
            "rollback",
            "--actor",
            "ops@example.com",
            "--pointer-file",
            str(pointer_file),
        ],
    )
    assert rollback_res.exit_code == 0
    rolled = yaml.safe_load(pointer_file.read_text(encoding="utf-8"))
    rolled_ptr = rolled["pointers"]["gcp:us-west4:worker:amd64"]
    assert rolled_ptr["active_image_id"] == "img-1"
    assert rolled_ptr["previous_image_id"] == "img-2"


def test_promote_rejects_blocked_image_with_registry_check(tmp_path: Path) -> None:
    """promote refuses to promote a Trivy-blocked image when checking registry."""
    pointer_file = _write_pointer_file(tmp_path, active="img-1", previous=None)
    fake_registry = MagicMock()
    fake_registry.list_images.return_value = [
        WorkerImageRecord(
            image_id="img-bad",
            csp=CspProvider.GCP,
            region="us-west4",
            state=ImageLifecycleState.BLOCKED,
            trivy_status="blocked",
            trivy_critical=3,
        )
    ]
    with patch(
        "hexaqueue_cli.commands.topology_image._resolve_registry",
        return_value=fake_registry,
    ):
        result = runner.invoke(
            topology_app,
            [
                "image",
                "promote",
                "--image",
                "img-bad",
                "--actor",
                "admin",
                "--project-id",
                "hexaqueue-gcp-poc",
                "--pointer-file",
                str(pointer_file),
            ],
        )
    assert result.exit_code == 1
    assert "not promotable" in result.output
