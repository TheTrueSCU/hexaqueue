"""Unit tests for ``.github/scripts/rerun_failed_jobs.py``."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest


def _load_module() -> ModuleType:
    script_path = (
        Path(__file__).resolve().parents[3]
        / ".github"
        / "scripts"
        / "rerun_failed_jobs.py"
    )
    spec = importlib.util.spec_from_file_location("rerun_failed_jobs", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_canonicalize_run_id_strips_duplicate_attempts() -> None:
    """Verify duplicate -attempt-<n> suffixes are collapsed at the boundary."""
    mod = _load_module()
    assert (
        mod.canonicalize_run_id("github-action-123-attempt-1-attempt-1")
        == "github-action-123-attempt-1"
    )
    assert (
        mod.canonicalize_run_id("github-action-123-attempt-2")
        == "github-action-123-attempt-2"
    )


def test_rerun_failed_jobs_async_returns_zero_and_sets_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify async mode invokes hq rerun run --failed-only and sets reran=true."""
    mod = _load_module()
    out_file = tmp_path / "github_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))

    with patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(
            args=[], returncode=0, stdout="{}", stderr=""
        ),
    ) as mock_run:
        rc = mod.rerun_failed_jobs(
            "github-action-99-attempt-1",
            mode="async",
            probe_attempt="1",
            run_attempt=2,
        )

    assert rc == 0
    assert "reran=true" in out_file.read_text(encoding="utf-8")
    called_args = mock_run.call_args[0][0]
    assert "rerun" in called_args
    assert "github-action-99-attempt-1" in called_args
    assert "--failed-only" in called_args


def test_rerun_failed_jobs_falls_back_when_run_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify missing run on controller emits reran=false and exits 0 for fallback."""
    mod = _load_module()
    out_file = tmp_path / "github_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))

    with patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="Run with ID 'x' not found"
        ),
    ):
        rc = mod.rerun_failed_jobs(
            "github-action-99-attempt-1",
            mode="sync",
            probe_attempt="1",
            run_attempt=2,
        )

    assert rc == 0
    assert "reran=false" in out_file.read_text(encoding="utf-8")


def test_rerun_failed_jobs_sync_polls_until_succeeded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify sync mode polls hq run status until terminal SUCCEEDED."""
    mod = _load_module()
    out_file = tmp_path / "github_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))

    responses = [
        subprocess.CompletedProcess(args=[], returncode=0, stdout="{}", stderr=""),
        subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"state": "RUNNING", "outcome": None}),
            stderr="",
        ),
        subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"state": "DONE", "outcome": "SUCCEEDED"}),
            stderr="",
        ),
    ]
    with patch.object(subprocess, "run", side_effect=responses):
        rc = mod.rerun_failed_jobs(
            "github-action-99-attempt-1",
            mode="sync",
            probe_attempt="1",
            run_attempt=2,
            poll_interval_seconds=0.01,
            timeout_seconds=5.0,
        )

    assert rc == 0
    assert "reran=true" in out_file.read_text(encoding="utf-8")


def test_rerun_failed_jobs_skips_when_probe_ran_on_same_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Re-run all jobs (probe_attempt == run_attempt) emits reran=false."""
    mod = _load_module()
    out_file = tmp_path / "github_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))

    with patch.object(subprocess, "run") as mock_run:
        rc = mod.rerun_failed_jobs(
            "github-action-99-attempt-2",
            mode="sync",
            probe_attempt="2",
            run_attempt=2,
        )

    assert rc == 0
    assert "reran=false" in out_file.read_text(encoding="utf-8")
    mock_run.assert_not_called()
