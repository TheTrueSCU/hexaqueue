"""Unit tests for test_runs workspace helpers."""

from hexaqueue_server.adapters.api.test_slices.workspace import (
    _resolve_session_workspace_dir,
)


def test_resolve_session_workspace_dir_smoke() -> None:
    """Verify _resolve_session_workspace_dir returns a Path."""
    p = _resolve_session_workspace_dir("sess-123")
    assert p.name == "sess-123"
