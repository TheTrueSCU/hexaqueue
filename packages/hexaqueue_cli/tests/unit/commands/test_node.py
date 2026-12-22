"""Unit tests for hq node CLI commands."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from hexaqueue_cli.domain.session import LocalCliSession, set_default_session
from hexaqueue_cli.main import app
from hexaqueue_worker.domain.pty import PtySessionInfo

runner = CliRunner()


@pytest.fixture(autouse=True)
def setup_session() -> None:
    """Hermetic session fixture."""
    session = LocalCliSession(concurrency=2)
    set_default_session(session)


def test_cli_node_list_command() -> None:
    """Verify hq node list displays registered compute nodes."""
    res = runner.invoke(app, ["node", "list"])
    assert res.exit_code == 0


def test_cli_node_ssh_requires_positive_admin_elevation() -> None:
    """Verify hq node ssh enforces least privilege and requires --admin."""
    # 1. Unprivileged call without --admin is rejected
    res_denied = runner.invoke(app, ["node", "ssh", "worker-01"])
    assert res_denied.exit_code == 1
    assert "Permission denied" in res_denied.stdout
    assert "--admin" in res_denied.stdout

    # 2. Privileged call with explicit --admin succeeds
    res_allowed = runner.invoke(app, ["node", "ssh", "worker-01", "--admin"])
    assert res_allowed.exit_code == 0
    assert "Bastion terminal session" in res_allowed.stdout
    assert "worker-01" in res_allowed.stdout


def test_cli_node_ssh_direct_mode() -> None:
    """Verify hq node ssh --direct invokes ssh jump host command.

    Notes/Architectural Intent:
        Ensures out-of-band direct bastion access connects via jump host.
    """
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        res = runner.invoke(
            app,
            [
                "node",
                "ssh",
                "10.0.2.202",
                "--admin",
                "--direct",
                "--jump-host",
                "1.2.3.4",
            ],
        )
        assert res.exit_code == 0
        mock_run.assert_called_once()
        args = mock_run.call_args[0][0]
        assert "-J" in args
        assert "ubuntu@1.2.3.4" in args
        assert "ubuntu@10.0.2.202" in args


def test_node_ssh_direct_failure() -> None:
    """Verify 'hq node ssh --direct' propagates non-zero exit code."""
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=5)
        res = runner.invoke(app, ["node", "ssh", "10.0.2.202", "--admin", "--direct"])
        assert res.exit_code == 5


def test_node_ssh_direct_interrupt() -> None:
    """Verify 'hq node ssh --direct' exits with 130 on KeyboardInterrupt."""
    with patch("subprocess.run", side_effect=KeyboardInterrupt):
        res = runner.invoke(app, ["node", "ssh", "10.0.2.202", "--admin", "--direct"])
        assert res.exit_code == 130


def test_node_ssh_bastion_failure() -> None:
    """Verify 'hq node ssh' handles bastion session error gracefully."""
    with patch(
        "hexaqueue_cli.commands.node.LocalClientAdapter.create_bastion_session",
        side_effect=RuntimeError("Bastion unavailable"),
    ):
        res = runner.invoke(app, ["node", "ssh", "node-1", "--admin"])
        assert res.exit_code == 1


def test_cli_node_commands_forward_url() -> None:
    """Verify --url passes through hq node list and hq node ssh to LocalClientAdapter."""
    mock_client = MagicMock()
    mock_client.get_nodes = AsyncMock(return_value=[])
    mock_client.create_bastion_session = AsyncMock(
        return_value=PtySessionInfo(
            session_id="bastion-rem",
            job_id="bastion-w1",
            user_id="alice",
            pid=77,
        )
    )
    with patch(
        "hexaqueue_cli.commands.node.LocalClientAdapter", return_value=mock_client
    ) as mock_cls:
        res_list = runner.invoke(
            app,
            ["node", "list", "--url", "http://ctrl:8000", "--user", "alice", "--admin"],
        )
        assert res_list.exit_code == 0
        res_ssh = runner.invoke(
            app,
            [
                "node",
                "ssh",
                "w1",
                "--admin",
                "--user",
                "alice",
                "--url",
                "http://ctrl:8000",
            ],
        )
        assert res_ssh.exit_code == 0
        assert "bastion-rem" in res_ssh.stdout

    assert mock_cls.call_count == 2
    assert mock_cls.call_args_list[0].kwargs == {"controller_url": "http://ctrl:8000"}
    assert mock_cls.call_args_list[1].kwargs == {"controller_url": "http://ctrl:8000"}


def test_node_join_resolves_context_and_runs_worker(
    tmp_path: Any, monkeypatch: Any
) -> None:
    """Verify hq node join resolves active context, sets labels, and invokes WorkerAgent."""
    from hexaqueue_cli.domain.contexts import ClusterContext

    pid_file = tmp_path / "workstation-worker.pid"
    monkeypatch.setenv("HEXAQUEUE_WORKSTATION_PID_FILE", str(pid_file))

    ctx = ClusterContext(
        name="prod",
        controller_url="https://ctrl.tail.ts.net",
        user_id="rjdw",
        token="secret-worker-tok",
    )
    captured_configs: list[Any] = []

    from .conftest import FakeWorkerAgentFactory

    _FakeWorkerAgent = FakeWorkerAgentFactory(captured_configs, pid_file)

    with (
        patch("hexaqueue_cli.commands.node.resolve_active_context", return_value=ctx),
        patch("hexaqueue_cli.commands.node.WorkerAgent", _FakeWorkerAgent),
    ):
        res = runner.invoke(
            app,
            [
                "node",
                "join",
                "--context",
                "prod",
                "--admin",
                "--pool",
                "laptop",
                "--max-jobs",
                "2",
                "--container",
                "--max-cpu-pct",
                "65",
                "--max-memory-mb",
                "4096",
                "--worker-id",
                "laptop-1",
            ],
        )

    assert res.exit_code == 0
    assert len(captured_configs) == 1
    cfg = captured_configs[0]
    assert cfg.controller_url == "https://ctrl.tail.ts.net"
    assert cfg.auth_token == "secret-worker-tok"
    assert cfg.worker_id == "laptop-1"
    assert cfg.max_jobs == 2
    assert cfg.max_cpu_pct == 65.0
    assert cfg.max_memory_mb == 4096
    assert cfg.labels["pool"] == "laptop"
    assert cfg.labels["workstation"] == "true"
    assert cfg.labels["container_isolation"] == "true"
    assert not pid_file.exists()


def test_node_join_rejects_pool_without_admin(tmp_path: Any, monkeypatch: Any) -> None:
    """Verify hq node join rejects --pool when --admin is not supplied."""
    from hexaqueue_cli.domain.contexts import ClusterContext

    monkeypatch.setenv(
        "HEXAQUEUE_WORKSTATION_PID_FILE", str(tmp_path / "workstation-worker.pid")
    )
    ctx = ClusterContext(
        name="prod",
        controller_url="https://ctrl.tail.ts.net",
        user_id="rjdw",
        token="secret-worker-tok",
    )
    with patch("hexaqueue_cli.commands.node.resolve_active_context", return_value=ctx):
        res = runner.invoke(
            app,
            ["node", "join", "--context", "prod", "--pool", "laptop"],
        )

    assert res.exit_code != 0
    assert "--pool is only permitted with --admin" in res.output


def test_node_leave_handles_missing_and_stale_pid(
    tmp_path: Any, monkeypatch: Any
) -> None:
    """Verify hq node leave handles missing or stale PID files cleanly."""
    pid_file = tmp_path / "workstation-worker.pid"
    monkeypatch.setenv("HEXAQUEUE_WORKSTATION_PID_FILE", str(pid_file))

    res_missing = runner.invoke(app, ["node", "leave"])
    assert res_missing.exit_code == 0
    assert "No active workstation worker PID file" in res_missing.output

    pid_file.write_text("999999", encoding="utf-8")
    with patch("os.kill", side_effect=ProcessLookupError):
        res_stale = runner.invoke(app, ["node", "leave", "--admin"])
    assert res_stale.exit_code == 0
    assert not pid_file.exists()


def test_node_leave_requires_admin_for_team_and_shared(
    tmp_path: Any, monkeypatch: Any
) -> None:
    """Verify TEAM/SHARED nodes require --admin to leave while PERSONAL does not."""
    pid_file = tmp_path / "workstation-worker.pid"
    tier_file = pid_file.with_suffix(".tier")
    monkeypatch.setenv("HEXAQUEUE_WORKSTATION_PID_FILE", str(pid_file))

    for tier in ("TEAM", "SHARED"):
        pid_file.write_text("12345", encoding="utf-8")
        tier_file.write_text(tier, encoding="utf-8")
        with patch("os.kill") as mock_kill:
            res_denied = runner.invoke(app, ["node", "leave"])
            assert res_denied.exit_code != 0
            assert f"Leaving a {tier} node requires --admin" in res_denied.output
            mock_kill.assert_not_called()

            res_admin = runner.invoke(app, ["node", "leave", "--admin"])
            assert res_admin.exit_code == 0
            mock_kill.assert_called_once()

    pid_file.write_text("12345", encoding="utf-8")
    tier_file.write_text("PERSONAL", encoding="utf-8")
    with patch("os.kill") as mock_kill:
        res_personal = runner.invoke(app, ["node", "leave"])
        assert res_personal.exit_code == 0
        mock_kill.assert_called_once()

    tier_file.unlink(missing_ok=True)
    with patch("os.kill") as mock_kill:
        res_missing_tier = runner.invoke(app, ["node", "leave"])
        assert res_missing_tier.exit_code != 0
        assert "requires --admin" in res_missing_tier.output
        mock_kill.assert_not_called()

        res_missing_tier_admin = runner.invoke(app, ["node", "leave", "--admin"])
        assert res_missing_tier_admin.exit_code == 0
        mock_kill.assert_called_once()


def test_build_workstation_agent_config_ocpus_cap() -> None:
    """Verify --ocpus clamps advertised cores to [1, os.cpu_count()]."""
    import os

    from hexaqueue_cli.commands.node import _build_workstation_agent_config

    host_cpus = max(1, os.cpu_count() or 1)
    default_cfg = _build_workstation_agent_config(
        context=None,
        url="http://127.0.0.1:8000",
        token="tok",
        pool=None,
        max_jobs=1,
        container=False,
        max_cpu_pct=None,
        max_memory_mb=None,
        idle_only=False,
        idle_timeout=0.0,
        worker_id="laptop-1",
    )
    assert default_cfg.ocpus == host_cpus

    capped_cfg = _build_workstation_agent_config(
        context=None,
        url="http://127.0.0.1:8000",
        token="tok",
        pool=None,
        max_jobs=1,
        container=False,
        max_cpu_pct=None,
        max_memory_mb=None,
        idle_only=False,
        idle_timeout=0.0,
        worker_id="laptop-1",
        ocpus=2,
    )
    assert capped_cfg.ocpus == min(2, host_cpus)

    over_cfg = _build_workstation_agent_config(
        context=None,
        url="http://127.0.0.1:8000",
        token="tok",
        pool=None,
        max_jobs=1,
        container=False,
        max_cpu_pct=None,
        max_memory_mb=None,
        idle_only=False,
        idle_timeout=0.0,
        worker_id="laptop-1",
        ocpus=host_cpus + 99,
    )
    assert over_cfg.ocpus == host_cpus
