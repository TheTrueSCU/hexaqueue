"""Unit tests for pytest_hexaqueue coverage path helpers."""

from pytest_hexaqueue.infra.plugin.coverage import _normalize_cov_sources


def test_normalize_cov_sources_smoke() -> None:
    """Verify _normalize_cov_sources normalizes list/str inputs."""
    assert _normalize_cov_sources(["src/pkg"]) == ["src/pkg"]
