"""Tests for ``.github/scripts/action_main.py``.

Notes/Architectural Intent:
    Verifies local-only bypass, ``$RUNNER_TEMP`` credential hydration,
    ``::add-mask::`` secret masking, and ``$GITHUB_OUTPUT`` / ``$GITHUB_STATE``
    emission without requiring a live GitHub Actions runner.
"""

from __future__ import annotations

import base64
import json
import stat
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from _pytest.capture import CaptureFixture
    from _pytest.monkeypatch import MonkeyPatch


def test_action_main_local_only_bypasses_and_writes_outputs(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    load_gh_script: Callable[[str], ModuleType],
) -> None:
    """Verify ``local-only=true`` skips setup, emits false outputs, and saves state."""
    action_main = load_gh_script("action_main")
    gh_output = tmp_path / "github_output"
    gh_state = tmp_path / "github_state"
    gh_summary = tmp_path / "github_summary"
    gh_env = tmp_path / "github_env"

    monkeypatch.setenv("INPUT_LOCAL-ONLY", "true")
    monkeypatch.setenv("INPUT_STEP-SUMMARY", "true")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_output))
    monkeypatch.setenv("GITHUB_STATE", str(gh_state))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(gh_summary))
    monkeypatch.setenv("GITHUB_ENV", str(gh_env))

    rc = action_main.main()
    assert rc == 0
    out_text = gh_output.read_text(encoding="utf-8")
    assert "cluster_ready=false" in out_text
    assert "cluster-ready=false" in out_text
    state_text = gh_state.read_text(encoding="utf-8")
    assert "LOCAL_ONLY=true" in state_text
    assert "Hexaqueue Cloud Bypassed" in gh_summary.read_text(encoding="utf-8")


def test_hydrate_cluster_env_uses_runner_temp_and_masks_secrets(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture[str],
    load_gh_script: Callable[[str], ModuleType],
) -> None:
    """Verify cluster-env is written to RUNNER_TEMP (0600) with ::add-mask::."""
    action_main = load_gh_script("action_main")
    gh_env = tmp_path / "github_env"
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    runner_temp = tmp_path / "runner_temp"
    runner_temp.mkdir()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("GITHUB_ENV", str(gh_env))

    b64_key = base64.b64encode(b"FAKE-PRIVATE-KEY").decode("ascii")
    payload = "\n".join(
        [
            "HEXAQUEUE_CLUSTER_HOST=10.0.0.1",
            "HEXAQUEUE_CLUSTER_TOKEN=super-secret-token-123",
            f"HEXAQUEUE_SSH_KEY_B64={b64_key}",
        ]
    )

    env_file = action_main._hydrate_cluster_env(payload, runner_temp)
    assert env_file is not None
    assert env_file.parent == runner_temp
    assert not (Path.cwd() / ".env").exists()
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600

    ssh_key = fake_home / ".ssh" / "hexaqueue_ci_id"
    assert ssh_key.read_bytes() == b"FAKE-PRIVATE-KEY"
    assert stat.S_IMODE(ssh_key.stat().st_mode) == 0o600

    captured = capsys.readouterr()
    assert "::add-mask::super-secret-token-123" in captured.out
    assert f"::add-mask::{b64_key}" in captured.out

    env_text = gh_env.read_text(encoding="utf-8")
    assert "HEXAQUEUE_CLUSTER_HOST=10.0.0.1" in env_text
    assert f"HEXAQUEUE_SSH_KEY={ssh_key}" in env_text
    assert "HEXAQUEUE_SSH_KEY_B64" not in env_text


def test_resolve_head_sha_prefers_pull_request_head_sha(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    load_gh_script: Callable[[str], ModuleType],
) -> None:
    """Verify _resolve_head_sha uses pull_request.head.sha instead of merge commit GITHUB_SHA."""
    action_main = load_gh_script("action_main")
    event_file = tmp_path / "event.json"
    event_file.write_text(
        json.dumps({"pull_request": {"head": {"sha": "abc123prhead"}}}),
        encoding="utf-8",
    )

    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    monkeypatch.setenv("GITHUB_SHA", "merge999sha")
    resolved_pr = action_main._resolve_head_sha()
    assert resolved_pr == "abc123prhead"

    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    resolved_push = action_main._resolve_head_sha()
    assert resolved_push == "merge999sha"


def test_action_main_cancel_role_invokes_cancel_script(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    load_gh_script: Callable[[str], ModuleType],
) -> None:
    """Verify role=cancel invokes cancel_orphaned_workload.py for active ID files."""
    action_main = load_gh_script("action_main")
    run_id_file = tmp_path / "run.id"
    run_id_file.write_text("run-123", encoding="utf-8")
    gh_state = tmp_path / "github_state"
    gh_state.write_text("", encoding="utf-8")

    monkeypatch.setenv("INPUT_ROLE", "cancel")
    monkeypatch.setenv("HEXAQUEUE_RUN_ID_FILE", str(run_id_file))
    monkeypatch.delenv("HEXAQUEUE_SESSION_ID_FILE", raising=False)
    monkeypatch.setenv("GITHUB_STATE", str(gh_state))

    recorded: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: object) -> object:
        recorded.append(cmd)
        return type("_Res", (), {"returncode": 0})()

    monkeypatch.setattr(action_main.subprocess, "run", _fake_run)
    rc = action_main.main()
    assert rc == 0
    assert len(recorded) == 1
    assert "--kind" in recorded[0]
    assert "run" in recorded[0]
    assert str(run_id_file) in recorded[0]


def test_action_main_finalize_role_invokes_finalize_script(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    load_gh_script: Callable[[str], ModuleType],
) -> None:
    """Verify role=finalize delegates to finalize_async.sh and skips duration when disabled."""
    action_main = load_gh_script("action_main")
    gh_state = tmp_path / "github_state"
    gh_state.write_text("", encoding="utf-8")

    monkeypatch.setenv("INPUT_ROLE", "finalize")
    monkeypatch.setenv("INPUT_HEAD-SHA", "a" * 40)
    monkeypatch.setenv("INPUT_GH-RUN-ID", "999")
    monkeypatch.setenv("INPUT_UPDATE-PR-DURATION", "false")
    monkeypatch.setenv("GITHUB_STATE", str(gh_state))

    recorded: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: object) -> object:
        recorded.append(cmd)
        return type("_Res", (), {"returncode": 0})()

    monkeypatch.setattr(action_main.subprocess, "run", _fake_run)
    rc = action_main.main()
    assert rc == 0
    assert len(recorded) == 1
    assert recorded[0][0] == "bash"
    assert recorded[0][1].endswith("finalize_async.sh")


def test_action_main_exports_fail_fast_env(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    load_gh_script: Callable[[str], ModuleType],
) -> None:
    """Verify INPUT_FAIL-FAST=true exports HEXAQUEUE_FAIL_FAST=true to GITHUB_ENV."""
    action_main = load_gh_script("action_main")
    gh_env = tmp_path / "github_env"
    gh_env.write_text("", encoding="utf-8")
    gh_output = tmp_path / "github_output"
    gh_output.write_text("", encoding="utf-8")
    gh_state = tmp_path / "github_state"
    gh_state.write_text("", encoding="utf-8")
    runner_temp = tmp_path / "runner_temp"
    runner_temp.mkdir()

    monkeypatch.setenv("INPUT_ROLE", "setup")
    monkeypatch.setenv("INPUT_LOCAL-ONLY", "false")
    monkeypatch.setenv("INPUT_AUTO-TUNNEL", "false")
    monkeypatch.setenv("INPUT_STEP-SUMMARY", "false")
    monkeypatch.setenv("INPUT_FAIL-FAST", "true")
    monkeypatch.setenv("GITHUB_ENV", str(gh_env))
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_output))
    monkeypatch.setenv("GITHUB_STATE", str(gh_state))
    monkeypatch.setenv("RUNNER_TEMP", str(runner_temp))

    monkeypatch.setattr(action_main, "_ensure_cli_installed", lambda _v: None)
    monkeypatch.setattr(action_main, "_hydrate_cluster_env", lambda _p, _t: None)
    monkeypatch.setattr(
        action_main.subprocess,
        "run",
        lambda *_a, **_kw: type(
            "_Res", (), {"returncode": 0, "stdout": "[]", "stderr": ""}
        )(),
    )

    rc = action_main.main()
    assert rc == 0
    assert "HEXAQUEUE_FAIL_FAST=true" in gh_env.read_text(encoding="utf-8")
