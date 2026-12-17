"""Unit tests for inspect commands."""

from hexaqueue_cli.commands.inspect import _extract_job_owner


def test_extract_job_owner_smoke() -> None:
    """Verify _extract_job_owner extracts owner from tags."""

    class _Job:
        tags = ["owner:alice"]
        user = "default"
        env = {}

    assert _extract_job_owner(_Job()) == "alice"
