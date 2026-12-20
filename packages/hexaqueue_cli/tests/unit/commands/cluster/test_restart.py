"""Unit tests for admin-only ``hq cluster restart`` CLI command."""

from __future__ import annotations

import subprocess
from typing import Any

import pytest
from typer.testing import CliRunner

from hexaqueue_cli.commands.cluster import app
from hexaqueue_cli.commands.cluster import restart as restart_mod

runner = CliRunner()


def test_cluster_restart_requires_admin() -> None:
    """Verify cluster restart fails closed when --admin is omitted."""
    result = runner.invoke(app, ["restart"])
    assert result.exit_code == 1
    assert "--admin" in result.output


def test_cluster_restart_now_requires_confirm() -> None:
    """Verify --now refuses non-interactive execution without --confirm."""
    result = runner.invoke(app, ["restart", "--admin", "--now"])
    assert result.exit_code == 1
    assert "--confirm" in result.output


def test_cluster_restart_blocks_tunnel_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify zero-trust tunnel user hexaqueue-ci cannot restart cluster services."""
    monkeypatch.setattr(
        restart_mod,
        "_resolve_admin_target",
        lambda **_k: ("127.0.0.1", "hexaqueue-ci", None),
    )
    result = runner.invoke(app, ["restart", "--admin", "--now", "--confirm"])
    assert result.exit_code == 1
    assert "SSH boundary violation" in result.output


def test_cluster_restart_graceful_drain_happy_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify graceful restart pauses intake, drains, restarts units, verifies health, and resumes."""
    api_calls: list[tuple[str, str, dict[str, Any] | None]] = []
    ssh_calls: list[list[str]] = []

    def _fake_api(
        method: str,
        _url: str,
        path: str,
        payload: dict[str, Any] | None = None,
        **_k: Any,
    ) -> Any:
        api_calls.append((method, path, payload))
        if path.startswith("/v1/jobs"):
            return []
        return {}

    def _fake_run(cmd: list[str], **_k: Any) -> subprocess.CompletedProcess[str]:
        ssh_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(
        restart_mod,
        "_resolve_admin_target",
        lambda **_k: ("10.0.0.5", "ubuntu", None),
    )
    monkeypatch.setattr(
        restart_mod,
        "_resolve_cluster_endpoint",
        lambda _p, _u: ("http://127.0.0.1:8000", "default"),
    )
    monkeypatch.setattr(restart_mod, "_cluster_api_request", _fake_api)
    monkeypatch.setattr(restart_mod.subprocess, "run", _fake_run)
    monkeypatch.setattr(restart_mod, "_poll_health", lambda *_a, **_k: (True, {}, 12.5))

    result = runner.invoke(app, ["restart", "--admin", "--reason", "upgrade"])
    assert result.exit_code == 0
    assert "Cluster restarted (drain)" in result.output
    assert len(ssh_calls) == 1
    assert "hexaqueue.service" in ssh_calls[0][-1]
    assert "hexaqueue-dashboard.service" in ssh_calls[0][-1]
    assert "hexaqueue-worker.service" in ssh_calls[0][-1]
    intake_calls = [c for c in api_calls if c[1] == "/v1/cluster/intake"]
    assert intake_calls[0][2] == {"accepting_jobs": False, "reason": "upgrade"}
    assert intake_calls[-1][2] == {
        "accepting_jobs": True,
        "reason": "cluster restart complete",
    }
    maint_calls = [c for c in api_calls if c[1] == "/v1/cluster/maintenance"]
    assert len(maint_calls) == 2
    assert maint_calls[0][2] is not None and maint_calls[0][2]["ended_at"] is None
    assert maint_calls[1][2] is not None and maint_calls[1][2]["ended_at"] is not None
