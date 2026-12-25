"""Unit tests for pytest_hexaqueue plugin option helpers."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from pytest_hexaqueue.infra.plugin.options import (
    _normalize_nodeid_for_cwd,
    _parse_slice_concurrency,
)


def test_parse_slice_concurrency_smoke() -> None:
    """Verify _parse_slice_concurrency parses auto and integer strings."""
    with patch("os.cpu_count", return_value=8):
        auto_val = _parse_slice_concurrency("auto")
        assert auto_val is not None and auto_val >= 1
        parsed_four = _parse_slice_concurrency("4")
        assert parsed_four == 4


def test_normalize_nodeid_for_cwd(tmp_path: Path) -> None:
    """Subpackage-relative nodeids normalize relative to workspace cwd."""
    test_file = tmp_path / "packages" / "pkg_a" / "tests" / "test_sample.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("", encoding="utf-8")

    fake_item: Any = SimpleNamespace(
        path=test_file,
        nodeid="tests/test_sample.py::test_ok",
    )
    with patch("pathlib.Path.cwd", return_value=tmp_path):
        normalized = _normalize_nodeid_for_cwd(fake_item)
    assert normalized == "packages/pkg_a/tests/test_sample.py::test_ok"

    outside_item: Any = SimpleNamespace(
        path=Path("/nonexistent/outside/test_other.py"),
        nodeid="tests/test_other.py::test_ok",
    )
    with patch("pathlib.Path.cwd", return_value=tmp_path):
        fallback = _normalize_nodeid_for_cwd(outside_item)
    assert fallback == "tests/test_other.py::test_ok"
