"""Tests for ``.github/scripts/action_post.py``.

Notes/Architectural Intent:
    Verifies ``post:`` lifecycle cleanup cancels any remaining run or test
    session ID files and tears down active SSH tunnels.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch


def test_action_post_cancels_remaining_ids_and_stops_tunnel(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    load_gh_script: Callable[[str], ModuleType],
) -> None:
    """Verify action_post invokes orphan cancellation and stops active tunnel."""
    action_post = load_gh_script("action_post")
    run_id_file = tmp_path / "run.id"
    session_id_file = tmp_path / "session.id"
    run_id_file.write_text("run-123", encoding="utf-8")
    session_id_file.write_text("sess-456", encoding="utf-8")

    monkeypatch.setenv("STATE_LOCAL_ONLY", "false")
    monkeypatch.setenv("STATE_CLUSTER_READY", "true")
    monkeypatch.setenv("STATE_PROBE_ONLY", "false")
    monkeypatch.setenv("STATE_RUN_ID_FILE", str(run_id_file))
    monkeypatch.setenv("STATE_SESSION_ID_FILE", str(session_id_file))

    calls: list[list[str]] = []

    class _FakeRes:
        returncode = 0

    def _fake_run(cmd: list[str], **_kwargs: object) -> _FakeRes:
        calls.append(cmd)
        return _FakeRes()

    monkeypatch.setattr(action_post.subprocess, "run", _fake_run)
    monkeypatch.setattr(action_post.shutil, "which", lambda _name: "/usr/bin/hq")

    rc = action_post.main()
    assert rc == 0
    assert any("--kind" in c and "run" in c for c in calls)
    assert any("--kind" in c and "test-session" in c for c in calls)
    assert ["hq", "cluster", "tunnel", "--stop"] in calls


def test_action_post_async_mode_preserves_workload_and_stops_tunnel(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    load_gh_script: Callable[[str], ModuleType],
) -> None:
    """Verify async mode leaves remote run/session running while stopping tunnel."""
    action_post = load_gh_script("action_post")
    run_id_file = tmp_path / "run.id"
    run_id_file.write_text("run-async-1", encoding="utf-8")

    monkeypatch.setenv("STATE_LOCAL_ONLY", "false")
    monkeypatch.setenv("STATE_ACTION_MODE", "async")
    monkeypatch.setenv("STATE_CLUSTER_READY", "true")
    monkeypatch.setenv("STATE_PROBE_ONLY", "false")
    monkeypatch.setenv("STATE_RUN_ID_FILE", str(run_id_file))

    calls: list[list[str]] = []

    class _FakeRes:
        returncode = 0

    def _fake_run(cmd: list[str], **_kwargs: object) -> _FakeRes:
        calls.append(cmd)
        return _FakeRes()

    monkeypatch.setattr(action_post.subprocess, "run", _fake_run)
    monkeypatch.setattr(action_post.shutil, "which", lambda _name: "/usr/bin/hq")

    rc = action_post.main()
    assert rc == 0
    assert calls == [["hq", "cluster", "tunnel", "--stop"]]
