"""Unit tests for hexaqueue_core.adapters.images package exports."""

from __future__ import annotations

from hexaqueue_core.adapters import images


def test_exports_gcp_and_oci_adapters() -> None:
    """Package re-exports GCP and OCI image registry adapters and parsers."""
    assert "GcpImageRegistryAdapter" in images.__all__
    assert "OciImageRegistryAdapter" in images.__all__
    assert "parse_gcp_image_record" in images.__all__
    assert "parse_oci_image_record" in images.__all__
