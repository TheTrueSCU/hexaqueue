"""Unit tests for hexaqueue_core.adapters.images package exports."""

from __future__ import annotations

from hexaqueue_core.adapters import images


def test_exports_gcp_adapter() -> None:
    """Package re-exports GcpImageRegistryAdapter and parse_gcp_image_record."""
    assert "GcpImageRegistryAdapter" in images.__all__
    assert "parse_gcp_image_record" in images.__all__
