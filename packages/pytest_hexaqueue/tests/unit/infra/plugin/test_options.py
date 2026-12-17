"""Unit tests for pytest_hexaqueue plugin option helpers."""

from pytest_hexaqueue.infra.plugin.options import _parse_slice_concurrency


def test_parse_slice_concurrency_smoke() -> None:
    """Verify _parse_slice_concurrency parses auto and integer strings."""
    auto_val = _parse_slice_concurrency("auto")
    assert auto_val is not None and auto_val >= 1
    assert _parse_slice_concurrency("4") == 4
