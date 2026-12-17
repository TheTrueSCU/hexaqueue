"""Unit tests for 'hq cluster' CLI commands and remote management helpers.

Notes/Architectural Intent:
    Verifies cluster management subcommands (status, ping, tunnel, sync) across healthy,
    unreachable, and error states using hermetic mocks without external network calls.
"""

from __future__ import annotations

import io
import json
import urllib.error
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import typer
from typer.testing import CliRunner

from hexaqueue_cli.commands.cluster import (
    _auto_select_online_host,
    _build_ssh_remote_sync_cmd,
    _build_ssh_tunnel_cmd,
    _cluster_api_request,
    _discover_candidates,
    _find_ssh_tunnel_pids,
    _parse_ssh_config_hosts,
    _poll_health,
    _probe_health,
    _probe_host_reachability,
    _probe_single_candidate,
    _resolve_admin_target,
    _resolve_cluster_endpoint,
    _resolve_tunnel_target,
    _stop_active_tunnels,
    _terminate_pids,
)
from hexaqueue_cli.main import app
from hexaqueue_core.domain.runner_config import HexaqueueProfileConfig

runner = CliRunner()


def test_probe_health_success() -> None:
    """Verify _probe_health succeeds when HTTP 200 JSON is returned.

    Notes/Architectural Intent:
        Validates decoding and latency measurement for healthy endpoints.
    """
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.read.return_value = json.dumps({"status": "ok"}).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        ok, payload, latency = _probe_health("http://127.0.0.1:8000")
        assert ok is True
        assert payload == {"status": "ok"}
        assert latency >= 0.0


def test_probe_health_failure() -> None:
    """Verify _probe_health returns (False, None, 0.0) upon network exception.

    Notes/Architectural Intent:
        Guarantees that connection refused, timeouts, or DNS failures degrade gracefully.
    """
    with patch("urllib.request.urlopen", side_effect=OSError("Connection refused")):
        ok, payload, latency = _probe_health("http://127.0.0.1:8000")
        assert ok is False
        assert payload is None
        assert latency == 0.0


def test_poll_health_success_immediate() -> None:
    """Verify _poll_health returns immediately when healthy probe is detected.

    Notes/Architectural Intent:
        Verifies polling loop terminates upon first successful probe.
    """
    with patch(
        "hexaqueue_cli.commands.cluster.ssh._probe_health",
        return_value=(True, {"status": "ok"}, 12.5),
    ):
        ok, payload, latency = _poll_health(
            "http://127.0.0.1:8000", timeout_seconds=5.0
        )
        assert ok is True
        assert payload == {"status": "ok"}
        assert latency == 12.5


def test_poll_health_timeout() -> None:
    """Verify _poll_health returns failure when deadline expires.

    Notes/Architectural Intent:
        Prevents infinite hang if remote cluster fails to start.
    """
    with (
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
            return_value=(False, None, 0.0),
        ),
        patch("time.sleep", return_value=None),
    ):
        ok, payload, latency = _poll_health(
            "http://127.0.0.1:8000", timeout_seconds=0.01
        )
        assert ok is False
        assert payload is None
        assert latency == 0.0


def test_find_ssh_tunnel_pids() -> None:
    """Verify _find_ssh_tunnel_pids extracts numeric PIDs from pgrep output.

    Notes/Architectural Intent:
        Validates accurate parsing of process listing output.
    """
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.stdout = "12345\n67890\ninvalid\n"

    with patch("subprocess.run", return_value=mock_proc):
        pids = _find_ssh_tunnel_pids(8000)
        assert pids == [12345, 67890]


def test_find_ssh_tunnel_pids_error() -> None:
    """Verify _find_ssh_tunnel_pids handles command exceptions cleanly.

    Notes/Architectural Intent:
        Ensures missing pgrep or permissions do not crash tunnel checks.
    """
    with patch("subprocess.run", side_effect=OSError("pgrep not found")):
        pids = _find_ssh_tunnel_pids(8000)
        assert pids == []


def test_terminate_pids() -> None:
    """Verify _terminate_pids sends SIGTERM and counts terminated processes.

    Notes/Architectural Intent:
        Ensures graceful SIGTERM termination with ProcessLookupError suppression.
    """
    with patch("os.kill") as mock_kill:
        mock_kill.side_effect = [None, ProcessLookupError]
        count = _terminate_pids([101, 102])
        assert count == 1


def test_build_ssh_tunnel_cmd() -> None:
    """Verify _build_ssh_tunnel_cmd builds expected command line options.

    Notes/Architectural Intent:
        Validates port mapping, private key inclusion, and zero-trust flags.
    """
    cmd = _build_ssh_tunnel_cmd(
        host="1.2.3.4",
        port=8000,
        remote_port=8000,
        user="ubuntu",
        key="/fake/key.pem",
        ssh_port=2222,
    )
    assert "-L" in cmd
    assert "8000:localhost:8000" in cmd
    assert "-i" in cmd
    assert "-p" in cmd
    assert "2222" in cmd
    assert "ubuntu@1.2.3.4" in cmd


def test_build_ssh_remote_sync_cmd() -> None:
    """Verify _build_ssh_remote_sync_cmd constructs git pull and uv sync pipeline.

    Notes/Architectural Intent:
        Ensures idempotent pull, hard reset, and uv sync script format.
    """
    cmd = _build_ssh_remote_sync_cmd(
        host="1.2.3.4",
        user="ubuntu",
        key="/fake/key.pem",
        ssh_port=22,
        repo_dir="~/test_dir",
        branch="develop",
    )
    assert "ubuntu@1.2.3.4" in cmd
    remote_script = cmd[-1]
    assert "cd ~/test_dir" in remote_script
    assert "git fetch origin develop" in remote_script
    assert "git reset --hard origin/develop" in remote_script
    assert "uv sync --all-packages --all-extras" in remote_script
    assert "hexaqueue.service" in remote_script


def test_resolve_cluster_endpoint() -> None:
    """Verify _resolve_cluster_endpoint prioritizes explicit URL over profile.

    Notes/Architectural Intent:
        Verifies CLI option precedence over profile defaults.
    """
    dummy_runner = HexaqueueProfileConfig(
        server_url="http://profile-url:8000", host="profile-host"
    )
    with (
        patch("hexaqueue_cli.commands.cluster.ssh.load_project_config"),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.resolve_runner_config",
            return_value=dummy_runner,
        ),
    ):
        url, host = _resolve_cluster_endpoint(profile="ci", explicit_url=None)
        assert url == "http://profile-url:8000"
        assert host == "profile-host"

        override_url, override_host = _resolve_cluster_endpoint(
            profile="ci", explicit_url="http://custom:9000"
        )
        assert override_url == "http://custom:9000"
        assert override_host == "profile-host"


def test_cluster_status_healthy_table() -> None:
    """Verify 'hq cluster status' renders Rich table when controller is online.

    Notes/Architectural Intent:
        Validates operator dashboard output for healthy status.
    """
    with patch(
        "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
        return_value=(True, {"timestamp": "2026-11-02T12:00:00Z"}, 15.2),
    ):
        result = runner.invoke(app, ["cluster", "status"])
        exit_code = result.exit_code
        output = result.output
        assert exit_code == 0
        assert "ONLINE" in output
        assert "Latency" in output


def test_cluster_status_unreachable_exit_1() -> None:
    """Verify 'hq cluster status' returns exit code 1 when controller is unreachable.

    Notes/Architectural Intent:
        Ensures scriptable failure detection for offline controllers.
    """
    with patch(
        "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
        return_value=(False, None, 0.0),
    ):
        result = runner.invoke(app, ["cluster", "status"])
        exit_code = result.exit_code
        output = result.output
        assert exit_code == 1
        assert "Hexaqueue Controller Unreachable" in output


def test_cluster_status_json_format() -> None:
    """Verify 'hq cluster status --format json' outputs valid JSON.

    Notes/Architectural Intent:
        Validates machine-readable structured output format for CI and automation.
    """
    with patch(
        "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
        return_value=(True, {"status": "ok"}, 10.0),
    ):
        result = runner.invoke(app, ["cluster", "status", "--format", "json"])
        exit_code = result.exit_code
        assert exit_code == 0
        parsed = json.loads(result.output)
        assert parsed["healthy"] is True
        assert parsed["latency_ms"] == 10.0


def test_cluster_status_yaml_format_unreachable() -> None:
    """Verify 'hq cluster status --format yaml' outputs YAML and exits with code 1 when down.

    Notes/Architectural Intent:
        Ensures non-zero exit code accompanies structured error states.
    """
    with patch(
        "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
        return_value=(False, None, 0.0),
    ):
        result = runner.invoke(app, ["cluster", "status", "--format", "yaml"])
        exit_code = result.exit_code
        assert exit_code == 1
        assert "healthy: false" in result.output


def test_cluster_ping_success() -> None:
    """Verify 'hq cluster ping' prints latency and returns 0 when healthy.

    Notes/Architectural Intent:
        Verifies fast ping latency probes.
    """
    with patch(
        "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
        return_value=(True, None, 8.42),
    ):
        result = runner.invoke(
            app, ["cluster", "ping", "--url", "http://127.0.0.1:8000"]
        )
        exit_code = result.exit_code
        output = result.output
        assert exit_code == 0
        assert "8.42 ms" in output


def test_cluster_ping_failure() -> None:
    """Verify 'hq cluster ping' exits 1 when probe fails.

    Notes/Architectural Intent:
        Verifies ping error handling.
    """
    with patch(
        "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
        return_value=(False, None, 0.0),
    ):
        result = runner.invoke(
            app, ["cluster", "ping", "--url", "http://127.0.0.1:8000"]
        )
        exit_code = result.exit_code
        assert exit_code == 1
        assert "Could not connect" in result.output


def test_cluster_tunnel_stop_existing() -> None:
    """Verify 'hq cluster tunnel --stop' kills active tunnel processes.

    Notes/Architectural Intent:
        Ensures clean teardown of background SSH forwarding processes.
    """
    with (
        patch(
            "hexaqueue_cli.commands.cluster.ssh._find_ssh_tunnel_pids",
            return_value=[999],
        ),
        patch("hexaqueue_cli.commands.cluster.ssh._terminate_pids", return_value=1),
    ):
        result = runner.invoke(app, ["cluster", "tunnel", "--stop", "--port", "8000"])
        exit_code = result.exit_code
        assert exit_code == 0
        assert "Terminated 1 SSH tunnel" in result.output


def test_cluster_tunnel_stop_none_found() -> None:
    """Verify 'hq cluster tunnel --stop' warns when no matching tunnel processes exist.

    Notes/Architectural Intent:
        Ensures idempotent tunnel stop behavior.
    """
    with patch(
        "hexaqueue_cli.commands.cluster.ssh._find_ssh_tunnel_pids", return_value=[]
    ):
        result = runner.invoke(app, ["cluster", "tunnel", "--stop", "--port", "8000"])
        exit_code = result.exit_code
        assert exit_code == 0
        assert "No active SSH tunnel found" in result.output


def test_cluster_tunnel_missing_host() -> None:
    """Verify 'hq cluster tunnel' exits with code 1 if target host cannot be resolved.

    Notes/Architectural Intent:
        Validates required configuration validation before spawning subprocess.
    """
    dummy_runner = HexaqueueProfileConfig(host=None)
    with (
        patch("hexaqueue_cli.commands.cluster.ssh.load_project_config"),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.resolve_runner_config",
            return_value=dummy_runner,
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.discover_and_merge_env",
            return_value={},
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._auto_select_online_host",
            return_value=None,
        ),
        patch.dict("os.environ", {}, clear=True),
    ):
        result = runner.invoke(app, ["cluster", "tunnel"])
        exit_code = result.exit_code
        assert exit_code == 1
        assert "Target host not specified" in result.output


def test_cluster_tunnel_already_healthy() -> None:
    """Verify 'hq cluster tunnel' exits early if local port is already healthy.

    Notes/Architectural Intent:
        Prevents redundant SSH tunnel processes when port is already forwarded.
    """
    dummy_runner = HexaqueueProfileConfig(host="1.2.3.4")
    with (
        patch("hexaqueue_cli.commands.cluster.lifecycle.load_project_config"),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle.resolve_runner_config",
            return_value=dummy_runner,
        ),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
            return_value=(True, {"status": "ok"}, 5.0),
        ),
    ):
        result = runner.invoke(app, ["cluster", "tunnel"])
        exit_code = result.exit_code
        assert exit_code == 0
        assert "already connected and healthy" in result.output


def test_cluster_tunnel_success() -> None:
    """Verify 'hq cluster tunnel' launches SSH and polls health until verified.

    Notes/Architectural Intent:
        Validates the happy path of background SSH tunnel creation.
    """
    dummy_runner = HexaqueueProfileConfig(host="1.2.3.4", ssh_user="ubuntu")
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.stderr = ""

    with (
        patch("hexaqueue_cli.commands.cluster.lifecycle.load_project_config"),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle.resolve_runner_config",
            return_value=dummy_runner,
        ),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
            return_value=(False, None, 0.0),
        ),
        patch("subprocess.run", return_value=mock_proc),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._poll_health",
            return_value=(True, {"status": "ok"}, 18.0),
        ),
    ):
        result = runner.invoke(app, ["cluster", "tunnel", "--port", "8000"])
        exit_code = result.exit_code
        assert exit_code == 0
        assert "Secure SSH Tunnel Established" in result.output


def test_cluster_tunnel_ssh_cmd_error() -> None:
    """Verify 'hq cluster tunnel' exits 1 when SSH subprocess exits non-zero.

    Notes/Architectural Intent:
        Ensures SSH client errors (e.g. key permissions, port bind failure) are surfaced.
    """
    dummy_runner = HexaqueueProfileConfig(host="1.2.3.4")
    mock_proc = MagicMock()
    mock_proc.returncode = 255
    mock_proc.stderr = "Permission denied (publickey)"

    with (
        patch("hexaqueue_cli.commands.cluster.lifecycle.load_project_config"),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle.resolve_runner_config",
            return_value=dummy_runner,
        ),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
            return_value=(False, None, 0.0),
        ),
        patch("subprocess.run", return_value=mock_proc),
    ):
        result = runner.invoke(app, ["cluster", "tunnel"])
        exit_code = result.exit_code
        assert exit_code == 1
        assert "SSH tunnel command failed" in result.output


def test_cluster_sync_missing_host() -> None:
    """Verify 'hq cluster sync' exits with code 1 if target host is unspecified.

    Notes/Architectural Intent:
        Validates argument checks before attempting SSH connection.
    """
    dummy_runner = HexaqueueProfileConfig(host=None)
    with (
        patch("hexaqueue_cli.commands.cluster.lifecycle.load_project_config"),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle.resolve_runner_config",
            return_value=dummy_runner,
        ),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle.discover_and_merge_env",
            return_value={},
        ),
        patch.dict("os.environ", {}, clear=True),
    ):
        result = runner.invoke(app, ["cluster", "sync"])
        exit_code = result.exit_code
        assert exit_code == 1
        assert "Target host not specified" in result.output


def test_cluster_sync_success() -> None:
    """Verify 'hq cluster sync' invokes SSH git sync command successfully.

    Notes/Architectural Intent:
        Validates remote update orchestration for remote clusters.
    """
    dummy_runner = HexaqueueProfileConfig(host="1.2.3.4", ssh_user="ubuntu")
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.stdout = "HEAD is now at 1234567\nResolved 50 packages in 2ms"

    with (
        patch("hexaqueue_cli.commands.cluster.lifecycle.load_project_config"),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle.resolve_runner_config",
            return_value=dummy_runner,
        ),
        patch("subprocess.run", return_value=mock_proc),
    ):
        result = runner.invoke(app, ["cluster", "sync"])
        exit_code = result.exit_code
        assert exit_code == 0
        assert "synchronized successfully" in result.output


def test_cluster_sync_failure() -> None:
    """Verify 'hq cluster sync' exits with code 1 when remote script fails.

    Notes/Architectural Intent:
        Ensures git or uv sync remote errors cause command failure.
    """
    dummy_runner = HexaqueueProfileConfig(host="1.2.3.4")
    mock_proc = MagicMock()
    mock_proc.returncode = 1
    mock_proc.stderr = "fatal: not a git repository"

    with (
        patch("hexaqueue_cli.commands.cluster.lifecycle.load_project_config"),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle.resolve_runner_config",
            return_value=dummy_runner,
        ),
        patch("subprocess.run", return_value=mock_proc),
    ):
        result = runner.invoke(app, ["cluster", "sync"])
        exit_code = result.exit_code
        assert exit_code == 1
        assert "Remote synchronization failed" in result.output


def test_cluster_sync_uses_env_key() -> None:
    """Verify 'hq cluster sync' resolves key from discover_and_merge_env.

    Notes/Architectural Intent:
        Validates zero-config key resolution during CI remote cluster sync.
    """
    dummy_runner = HexaqueueProfileConfig(host="1.2.3.4", ssh_user="ubuntu")
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.stdout = "HEAD is now at 1234567"

    with (
        patch("hexaqueue_cli.commands.cluster.lifecycle.load_project_config"),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle.resolve_runner_config",
            return_value=dummy_runner,
        ),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle.discover_and_merge_env",
            return_value={"HEXAQUEUE_SSH_KEY": "/path/to/ci_key"},
        ),
        patch("subprocess.run", return_value=mock_proc) as mock_run,
    ):
        result = runner.invoke(app, ["cluster", "sync"])
        exit_code = result.exit_code
        assert exit_code == 0
        cmd_args = mock_run.call_args[0][0]
        assert "-i" in cmd_args
        assert "/path/to/ci_key" in cmd_args


def test_parse_ssh_config_hosts(tmp_path: Path) -> None:
    """Verify _parse_ssh_config_hosts parses Host blocks matching cluster keywords.

    Notes/Architectural Intent:
        Validates parsing of ~/.ssh/config for zero-config cluster discovery.
    """
    sample_config = (
        "Host hq-prod\n"
        "  HostName 10.0.0.1\n"
        "  User ubuntu\n"
        "  Port 22\n"
        "  IdentityFile ~/.ssh/id_rsa\n\n"
        "Host unrelated-host\n"
        "  HostName 10.0.0.2\n"
    )
    fake_file = tmp_path / "ssh_config"
    fake_file.write_text(sample_config, encoding="utf-8")

    with patch("pathlib.Path.expanduser", return_value=fake_file):
        candidates = _parse_ssh_config_hosts()
        assert len(candidates) == 1
        assert candidates[0]["alias"] == "hq-prod"
        assert candidates[0]["host"] == "10.0.0.1"
        assert candidates[0]["user"] == "ubuntu"


def test_discover_candidates_aggregation() -> None:
    """Verify _discover_candidates aggregates environment and profile hosts.

    Notes/Architectural Intent:
        Validates deduplication and metadata extraction across sources.
    """
    dummy_project = MagicMock()
    dummy_profile = MagicMock(
        host="10.1.1.1", ssh_user="hexaqueue-ci", ssh_key=None, ssh_port=22
    )
    dummy_project.profiles = {"ci": dummy_profile}

    with (
        patch.dict("os.environ", {"HEXAQUEUE_CLUSTER_HOST": "10.2.2.2"}, clear=True),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.load_project_config",
            return_value=dummy_project,
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._parse_ssh_config_hosts",
            return_value=[],
        ),
    ):
        candidates = _discover_candidates("auto")
        hosts = [c["host"] for c in candidates]
        assert "10.2.2.2" in hosts
        assert "10.1.1.1" in hosts


def test_discover_cmd_table_output() -> None:
    """Verify 'hq cluster discover' renders table of discovered nodes.

    Notes/Architectural Intent:
        Verifies rich formatting and tunnel command hints.
    """
    mock_candidates = [
        {
            "host": "10.0.0.1",
            "provider": "Custom",
            "source": "env:HEXAQUEUE_CLUSTER_HOST",
            "user": "hexaqueue-ci",
        }
    ]
    with (
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._discover_candidates",
            return_value=mock_candidates,
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._probe_host_reachability",
            return_value=(True, 25.0),
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._probe_health",
            return_value=(True, {"cores": 4}, 12.0),
        ),
    ):
        result = runner.invoke(app, ["cluster", "discover"])
        exit_code = result.exit_code
        assert exit_code == 0
        assert "Discovered Hexaqueue Cluster Nodes" in result.output
        assert "10.0.0.1" in result.output
        assert "ONLINE" in result.output


def test_discover_cmd_empty() -> None:
    """Verify 'hq cluster discover' warns when no candidate nodes are found.

    Notes/Architectural Intent:
        Verifies friendly guidance when no nodes are configured.
    """
    with patch(
        "hexaqueue_cli.commands.cluster.lifecycle._discover_candidates", return_value=[]
    ):
        result = runner.invoke(app, ["cluster", "discover"])
        exit_code = result.exit_code
        assert exit_code == 0
        assert "No candidate cluster hosts discovered" in result.output


def test_discover_cmd_json_format() -> None:
    """Verify 'hq cluster discover --format json' outputs valid JSON structure.

    Notes/Architectural Intent:
        Validates machine-readable serialization of cluster topology.
    """
    mock_candidates = [
        {
            "host": "10.0.0.1",
            "provider": "Custom",
            "source": "env:HEXAQUEUE_CLUSTER_HOST",
            "user": "hexaqueue-ci",
        }
    ]
    with (
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._discover_candidates",
            return_value=mock_candidates,
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._probe_host_reachability",
            return_value=(True, 30.0),
        ),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
            return_value=(False, None, 0.0),
        ),
    ):
        result = runner.invoke(app, ["cluster", "discover", "--format", "json"])
        exit_code = result.exit_code
        assert exit_code == 0
        parsed = json.loads(result.output)
        assert len(parsed) == 1
        assert parsed[0]["host"] == "10.0.0.1"
        assert parsed[0]["status"] == "SSH_AVAILABLE"


def test_probe_host_reachability_empty() -> None:
    """Verify _probe_host_reachability returns False for empty or whitespace hosts.

    Notes/Architectural Intent:
        Prevents invalid socket creation attempts against blank hostnames.
    """
    res_empty = _probe_host_reachability("")
    assert res_empty == (False, 0.0)
    res_ws = _probe_host_reachability("   ")
    assert res_ws == (False, 0.0)


def test_probe_host_reachability_success() -> None:
    """Verify _probe_host_reachability returns True and positive latency on successful connection.

    Notes/Architectural Intent:
        Validates socket connect path and latency measurement.
    """
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    with patch("socket.create_connection", return_value=mock_conn):
        reachable, latency = _probe_host_reachability("10.0.0.1", port=22, timeout=1.0)
        assert reachable is True
        assert latency >= 0.0


def test_probe_host_reachability_failure() -> None:
    """Verify _probe_host_reachability catches socket exceptions and returns False.

    Notes/Architectural Intent:
        Guarantees network timeouts and refused connections do not raise uncaught errors.
    """
    with patch("socket.create_connection", side_effect=OSError("Host unreachable")):
        reachable, latency = _probe_host_reachability("10.0.0.1", port=22, timeout=1.0)
        assert reachable is False
        assert latency == 0.0


def test_auto_select_online_host() -> None:
    """Verify _auto_select_online_host iterates candidates and returns first reachable node.

    Notes/Architectural Intent:
        Ensures automatic selection ignores candidates with missing host or failed reachability.
    """
    candidates = [
        {"host": None, "provider": "invalid"},
        {"host": "10.0.0.2", "provider": "OCI", "ssh_port": 22},
        {"host": "10.0.0.3", "provider": "AWS", "ssh_port": 22},
    ]
    with (
        patch(
            "hexaqueue_cli.commands.cluster.ssh._discover_candidates",
            return_value=candidates,
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._probe_host_reachability"
        ) as mock_probe,
    ):
        mock_probe.side_effect = [(False, 0.0), (True, 15.0)]
        selected = _auto_select_online_host()
        assert selected is not None
        assert selected["host"] == "10.0.0.3"


def test_auto_select_online_host_none_reachable() -> None:
    """Verify _auto_select_online_host returns None when all candidates are unreachable.

    Notes/Architectural Intent:
        Gracefully signals lack of reachable cluster instances.
    """
    candidates = [{"host": "10.0.0.2", "provider": "OCI"}]
    with (
        patch(
            "hexaqueue_cli.commands.cluster.ssh._discover_candidates",
            return_value=candidates,
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._probe_host_reachability",
            return_value=(False, 0.0),
        ),
    ):
        selected = _auto_select_online_host()
        assert selected is None


def test_stop_active_tunnels() -> None:
    """Verify _stop_active_tunnels handles both empty and active process scenarios.

    Notes/Architectural Intent:
        Tests both early return when no tunnel is found and termination reporting when found.
    """
    with patch(
        "hexaqueue_cli.commands.cluster.ssh._find_ssh_tunnel_pids", return_value=[]
    ):
        # Should return cleanly without error
        _stop_active_tunnels(8000)

    with (
        patch(
            "hexaqueue_cli.commands.cluster.ssh._find_ssh_tunnel_pids",
            return_value=[1234],
        ),
        patch("hexaqueue_cli.commands.cluster.ssh._terminate_pids", return_value=1),
    ):
        _stop_active_tunnels(8000)


def test_resolve_tunnel_target_cli_explicit() -> None:
    """Verify _resolve_tunnel_target prioritizes explicit CLI arguments.

    Notes/Architectural Intent:
        Validates CLI flag precedence over defaults and environments.
    """
    res = _resolve_tunnel_target(
        profile=None,
        host="1.2.3.4",
        user="custom",
        key="/path/to/key",
        ssh_port=2222,
        remote_port=9000,
    )
    assert res == ("1.2.3.4", "custom", "/path/to/key", 2222, 9000)


def test_resolve_tunnel_target_auto_discovery() -> None:
    """Verify _resolve_tunnel_target falls back to auto-discovered online host.

    Notes/Architectural Intent:
        Verifies zero-configuration tunneling when no target host is specified.
    """
    mock_cand = {
        "host": "10.1.1.1",
        "user": "hexaqueue-ci",
        "key": "/auto/key",
        "ssh_port": 22,
        "provider": "Custom",
    }
    with (
        patch.dict("os.environ", {}, clear=True),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.discover_and_merge_env",
            return_value={},
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._auto_select_online_host",
            return_value=mock_cand,
        ),
    ):
        res = _resolve_tunnel_target(
            profile=None,
            host=None,
            user="hexaqueue-ci",
            key=None,
            ssh_port=22,
            remote_port=8000,
        )
        assert res[0] == "10.1.1.1"
        assert res[1] == "hexaqueue-ci"
        assert res[2] == "/auto/key"


def test_resolve_tunnel_target_error_when_unresolved() -> None:
    """Verify _resolve_tunnel_target exits with code 1 when no host can be found.

    Notes/Architectural Intent:
        Ensures clear failure when no candidate or profile host exists.
    """
    with (
        patch.dict("os.environ", {}, clear=True),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.discover_and_merge_env",
            return_value={},
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._auto_select_online_host",
            return_value=None,
        ),
        pytest.raises(typer.Exit),
    ):
        _resolve_tunnel_target(
            profile=None,
            host=None,
            user="hexaqueue-ci",
            key=None,
            ssh_port=22,
            remote_port=8000,
        )


def test_probe_single_candidate_offline() -> None:
    """Verify _probe_single_candidate returns OFFLINE when host is unreachable.

    Notes/Architectural Intent:
        Ensures candidate status is marked OFFLINE without attempting API probe.
    """
    cand = {"host": "10.9.9.9", "provider": "OCI"}
    with patch(
        "hexaqueue_cli.commands.cluster.ssh._probe_host_reachability",
        return_value=(False, 0.0),
    ):
        result = _probe_single_candidate(cand)
        status = result["status"]
        assert status == "OFFLINE"
        assert result["latency_ms"] is None


def test_probe_single_candidate_localhost_fallback() -> None:
    """Verify _probe_single_candidate applies localhost fallback logic.

    Notes/Architectural Intent:
        Validates local development fallback when localhost/127.0.0.1 is probed.
    """
    cand = {"host": "127.0.0.1", "provider": "Local"}
    with (
        patch(
            "hexaqueue_cli.commands.cluster.ssh._probe_host_reachability",
            return_value=(False, 0.0),
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._probe_health",
            return_value=(True, {"cores": 8}, 5.0),
        ),
    ):
        result = _probe_single_candidate(cand)
        status = result["status"]
        assert status == "ONLINE"
        assert result["cores"] == 8


def test_cluster_journal_cmd_success() -> None:
    """Verify 'hq cluster journal' invokes ssh with correct systemd flags.

    Notes/Architectural Intent:
        Ensures administrative journal log streaming constructs the proper command string.
    """
    with (
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._resolve_admin_target",
            return_value=("1.2.3.4", "ubuntu", None),
        ),
        patch("subprocess.run") as mock_run,
    ):
        mock_run.return_value = MagicMock(returncode=0)
        result = runner.invoke(app, ["cluster", "journal", "-n", "20", "--no-follow"])
        assert result.exit_code == 0
        mock_run.assert_called_once()
        args = mock_run.call_args[0][0]
        assert "ubuntu@1.2.3.4" in args
        assert "sudo journalctl -u hexaqueue.service -n 20 --no-pager" in args


def test_cluster_pool_cmd_remote_success() -> None:
    """Verify 'hq cluster pool' invokes remote inspection via SSH.

    Notes/Architectural Intent:
        Ensures remote pool inspection invokes 'hq cluster pool --local' on controller.
    """
    with (
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._resolve_admin_target",
            return_value=("1.2.3.4", "ubuntu", None),
        ),
        patch("subprocess.run") as mock_run,
    ):
        mock_run.return_value = MagicMock(returncode=0)
        result = runner.invoke(app, ["cluster", "pool"])
        assert result.exit_code == 0
        mock_run.assert_called_once()
        args = mock_run.call_args[0][0]
        assert "ubuntu@1.2.3.4" in args
        assert "hq cluster pool --local" in args[-1]


def test_cluster_pool_cmd_local_success() -> None:
    """Verify 'hq cluster pool --local' executes inspect_pool directly."""
    with patch(
        "hexaqueue_cli.commands.cluster.lifecycle.inspect_pool", return_value=0
    ) as mock_inspect:
        result = runner.invoke(app, ["cluster", "pool", "--local"])
        assert result.exit_code == 0
        mock_inspect.assert_called_once()


def test_cluster_pool_cmd_local_failure() -> None:
    """Verify 'hq cluster pool --local' propagates exit code on failure."""
    with patch("hexaqueue_cli.commands.cluster.lifecycle.inspect_pool", return_value=2):
        result = runner.invoke(app, ["cluster", "pool", "--local"])
        assert result.exit_code == 2


def test_cluster_intake_status_pause_resume_commands() -> None:
    """Verify 'hq cluster intake status|pause|resume' call server API and format output."""
    with patch(
        "hexaqueue_cli.commands.cluster.intake_notify._cluster_api_request",
        return_value={
            "accepting_jobs": False,
            "intake_pause_reason": "Maintenance window",
            "scaling_status": "IDLE",
        },
    ) as mock_req:
        pause_res = runner.invoke(
            app,
            [
                "cluster",
                "intake",
                "pause",
                "--reason",
                "Maintenance window",
                "--token",
                "tok",
            ],
        )
        assert pause_res.exit_code == 0
        assert "NOT ACCEPTING NEW JOBS" in pause_res.output
        assert mock_req.call_args.kwargs["payload"] == {
            "accepting_jobs": False,
            "reason": "Maintenance window",
        }

        status_res = runner.invoke(
            app, ["cluster", "intake", "status", "--format", "json"]
        )
        assert status_res.exit_code == 0
        assert '"accepting_jobs": false' in status_res.output

    with patch(
        "hexaqueue_cli.commands.cluster.intake_notify._cluster_api_request",
        return_value={"accepting_jobs": True, "intake_pause_reason": None},
    ) as mock_resume:
        resume_res = runner.invoke(
            app, ["cluster", "intake", "resume", "--token", "tok"]
        )
        assert resume_res.exit_code == 0
        assert "ACCEPTING JOBS" in resume_res.output
        assert mock_resume.call_args.kwargs["payload"] == {"accepting_jobs": True}


def test_cluster_notify_status_set_test_commands() -> None:
    """Verify 'hq cluster notify status|set|test' call server API and format output."""
    with patch(
        "hexaqueue_cli.commands.cluster.intake_notify._cluster_api_request",
        return_value={
            "ops_critical": ["ntfy://********/ops"],
            "ops_info": [],
            "budget": [],
            "runs_default": [],
            "cooldown_seconds": 120.0,
        },
    ) as mock_req:
        status_res = runner.invoke(
            app, ["cluster", "notify", "status", "--format", "json"]
        )
        assert status_res.exit_code == 0
        assert "ops_critical" in status_res.output

        set_res = runner.invoke(
            app,
            [
                "cluster",
                "notify",
                "set",
                "--ops-critical",
                "ntfy://tok@ntfy.sh/ops",
                "--cooldown",
                "120",
                "--token",
                "tok",
            ],
        )
        assert set_res.exit_code == 0
        assert "updated" in set_res.output
        assert mock_req.call_args.kwargs["payload"]["ops_critical"] == [
            "ntfy://tok@ntfy.sh/ops"
        ]

    with patch(
        "hexaqueue_cli.commands.cluster.intake_notify._cluster_api_request",
        return_value={"delivered": True, "category": "ops_critical", "target_count": 1},
    ):
        test_res = runner.invoke(
            app,
            [
                "cluster",
                "notify",
                "test",
                "--category",
                "ops_critical",
                "--token",
                "tok",
            ],
        )
        assert test_res.exit_code == 0
        assert "delivered" in test_res.output

    with patch(
        "hexaqueue_cli.commands.cluster.intake_notify._cluster_api_request",
        return_value={
            "user_id": "alice",
            "enabled": True,
            "targets": ["ntfy://********/alice"],
            "run_triggers": 120,
            "job_triggers": 48,
            "ownership_scope": "mine",
            "project_ids": [],
            "owner_ids": ["github-actions"],
        },
    ) as mock_prefs_req:
        prefs_show = runner.invoke(
            app, ["cluster", "notify", "prefs-show", "--format", "json"]
        )
        assert prefs_show.exit_code == 0
        assert "github-actions" in prefs_show.output

        prefs_set = runner.invoke(
            app,
            [
                "cluster",
                "notify",
                "prefs-set",
                "--targets",
                "ntfy://tok@ntfy.sh/alice",
                "--run-triggers",
                "TERMINAL",
                "--job-triggers",
                "FAILED,PREEMPTED",
                "--scope",
                "mine",
                "--owners",
                "github-actions",
            ],
        )
        assert prefs_set.exit_code == 0
        assert "updated" in prefs_set.output
        assert mock_prefs_req.call_args.kwargs["payload"]["run_triggers"] == "TERMINAL"
        assert (
            mock_prefs_req.call_args.kwargs["payload"]["job_triggers"]
            == "FAILED,PREEMPTED"
        )


def test_cluster_pool_cmd_remote_failure() -> None:
    """Verify 'hq cluster pool' propagates exit code when remote SSH command fails."""
    with (
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._resolve_admin_target",
            return_value=("1.2.3.4", "ubuntu", None),
        ),
        patch("subprocess.run") as mock_run,
    ):
        mock_run.return_value = MagicMock(returncode=12)
        result = runner.invoke(app, ["cluster", "pool"])
        assert result.exit_code == 12


def test_cluster_pool_cmd_keyboard_interrupt() -> None:
    """Verify 'hq cluster pool' exits with 130 on KeyboardInterrupt."""
    with (
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._resolve_admin_target",
            return_value=("1.2.3.4", "ubuntu", None),
        ),
        patch("subprocess.run", side_effect=KeyboardInterrupt),
    ):
        result = runner.invoke(app, ["cluster", "pool"])
        assert result.exit_code == 130


def test_cluster_status_degraded_503_renders_readiness() -> None:
    """Verify 'hq cluster status' renders degraded 503 readiness payload and exits 1."""
    payload = {
        "status": "degraded",
        "capacity_state": "AT_CAPACITY",
        "active_workers": 2,
        "pending_slices": 10,
        "active_leases": 2,
        "budget_strategy": "LINEAR_CREDIT_PACING",
        "pool_circuit": {"state": "OPEN", "trip_count": 3, "retry_after_seconds": 45.0},
    }
    with patch(
        "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
        return_value=(False, payload, 12.5),
    ):
        result = runner.invoke(app, ["cluster", "status"])
        assert result.exit_code == 1
        assert "DEGRADED" in result.output
        assert "AT_CAPACITY" in result.output
        assert "LINEAR_CREDIT_PACING" in result.output


def test_cluster_journal_unit_filters_and_non_tty() -> None:
    """Verify 'hq cluster journal' supports --unit, --since, --until, --grep, --no-tty."""
    with (
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._resolve_admin_target",
            return_value=("1.2.3.4", "ubuntu", None),
        ),
        patch("subprocess.run") as mock_run,
    ):
        mock_run.return_value = MagicMock(returncode=0)
        result = runner.invoke(
            app,
            [
                "cluster",
                "journal",
                "--unit",
                "worker",
                "--since",
                "1 hour ago",
                "--until",
                "now",
                "--grep",
                "ERR",
                "--no-tty",
                "--no-follow",
            ],
        )
        assert result.exit_code == 0
        args = mock_run.call_args[0][0]
        assert "-T" in args
        remote_cmd = args[-1]
        assert "hexaqueue-worker.service" in remote_cmd
        assert "--since '1 hour ago'" in remote_cmd
        assert "--until now" in remote_cmd
        assert "--grep ERR" in remote_cmd


def test_cluster_tunnel_status_and_keepalive() -> None:
    """Verify 'hq cluster tunnel --status' and '--keepalive' hermetic behavior."""
    with patch(
        "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
        return_value=(True, {"status": "ok"}, 5.0),
    ):
        res_status = runner.invoke(app, ["cluster", "tunnel", "--status"])
        assert res_status.exit_code == 0
        assert "ACTIVE" in res_status.output

        res_keepalive = runner.invoke(app, ["cluster", "tunnel", "--keepalive"])
        assert res_keepalive.exit_code == 0
        assert "keepalive healthy" in res_keepalive.output

    with patch(
        "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
        return_value=(False, None, 0.0),
    ):
        res_inactive = runner.invoke(app, ["cluster", "tunnel", "--status"])
        assert res_inactive.exit_code == 1
        assert "INACTIVE" in res_inactive.output


def test_cluster_budget_show_and_set_rbac() -> None:
    """Verify 'hq cluster budget show/set' enforces Mode 1 RBAC fail-closed gating."""
    sample_budget = {
        "configured": True,
        "strategy": "LINEAR_CREDIT_PACING",
        "spendable_remaining_usd": 120.5,
        "daily_cap_usd": 5.0,
        "daily_allowance_usd": 4.2,
        "recommended_max_nodes": 2,
    }
    with patch(
        "hexaqueue_cli.commands.cluster.ops._cluster_api_request",
        return_value=sample_budget,
    ):
        res_show = runner.invoke(app, ["cluster", "budget", "show", "--format", "json"])
        assert res_show.exit_code == 0
        assert "LINEAR_CREDIT_PACING" in res_show.output

    res_no_admin = runner.invoke(
        app, ["cluster", "budget", "set", "--strategy", "FREE_TIER_ONLY"]
    )
    assert res_no_admin.exit_code == 1
    assert "--admin" in res_no_admin.output

    with patch(
        "hexaqueue_cli.commands.cluster.ops._cluster_api_request",
        side_effect=RuntimeError("HTTP 403 Forbidden"),
    ):
        res_403 = runner.invoke(
            app, ["cluster", "budget", "set", "--strategy", "FREE_TIER_ONLY", "--admin"]
        )
        assert res_403.exit_code == 1

    with patch(
        "hexaqueue_cli.commands.cluster.ops._cluster_api_request",
        return_value={**sample_budget, "strategy": "FREE_TIER_ONLY"},
    ) as mock_req:
        res_ok = runner.invoke(
            app,
            [
                "cluster",
                "budget",
                "set",
                "--strategy",
                "FREE_TIER_ONLY",
                "--daily-cap",
                "1.0",
                "--admin",
            ],
        )
        assert res_ok.exit_code == 0
        assert "FREE_TIER_ONLY" in res_ok.output
        mock_req.assert_called_once()


def test_cluster_service_restart_safety_and_ssh_boundary() -> None:
    """Verify 'hq cluster service restart' enforces Mode 2 admin SSH boundary."""
    res_bad_target = runner.invoke(
        app, ["cluster", "service", "restart", "invalid", "--admin"]
    )
    assert res_bad_target.exit_code == 1

    res_no_admin = runner.invoke(app, ["cluster", "service", "restart", "worker"])
    assert res_no_admin.exit_code == 1
    assert "--admin" in res_no_admin.output

    with patch(
        "hexaqueue_cli.commands.cluster.ops._resolve_admin_target",
        return_value=("1.2.3.4", "hexaqueue-ci", None),
    ):
        res_tunnel_user = runner.invoke(
            app, ["cluster", "service", "restart", "worker", "--admin"]
        )
        assert res_tunnel_user.exit_code == 1
        assert "hexaqueue-ci" in res_tunnel_user.output

    with (
        patch(
            "hexaqueue_cli.commands.cluster.ops._resolve_admin_target",
            return_value=("1.2.3.4", "ubuntu", None),
        ),
        patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
    ):
        res_ok = runner.invoke(
            app, ["cluster", "service", "restart", "worker", "--admin", "--no-wait"]
        )
        assert res_ok.exit_code == 0
        args = mock_run.call_args[0][0]
        assert "sudo systemctl restart hexaqueue-worker.service" in args

    with (
        patch(
            "hexaqueue_cli.commands.cluster.ops._resolve_admin_target",
            return_value=("1.2.3.4", "ubuntu", None),
        ),
        patch("subprocess.run", return_value=MagicMock(returncode=0)),
        patch(
            "hexaqueue_cli.commands.cluster.ops._poll_health",
            return_value=(True, {"status": "ok"}, 8.0),
        ),
    ):
        res_ctrl = runner.invoke(
            app, ["cluster", "service", "restart", "controller", "--admin", "--wait"]
        )
        assert res_ctrl.exit_code == 0
        assert "Controller ready" in res_ctrl.output

    with (
        patch(
            "hexaqueue_cli.commands.cluster.ops._resolve_admin_target",
            return_value=("1.2.3.4", "ubuntu", None),
        ),
        patch("subprocess.run", return_value=MagicMock(returncode=1, stderr="boom")),
    ):
        res_fail = runner.invoke(
            app, ["cluster", "service", "restart", "worker", "--admin"]
        )
        assert res_fail.exit_code == 1


def test_cluster_budget_yaml_and_optional_fields() -> None:
    """Verify YAML/JSON output and optional budget fields for budget show/set."""
    sample_budget = {
        "configured": True,
        "strategy": "LINEAR_CREDIT_PACING",
        "spendable_remaining_usd": 120.5,
    }
    with patch(
        "hexaqueue_cli.commands.cluster.ops._cluster_api_request",
        return_value=sample_budget,
    ):
        res_yaml = runner.invoke(app, ["cluster", "budget", "show", "--format", "yaml"])
        assert res_yaml.exit_code == 0
        assert "LINEAR_CREDIT_PACING" in res_yaml.output

        res_set_json = runner.invoke(
            app,
            [
                "cluster",
                "budget",
                "set",
                "--strategy",
                "LINEAR_CREDIT_PACING",
                "--total-credits",
                "300",
                "--reserve-credits",
                "20",
                "--hourly-cost",
                "0.5",
                "--admin",
                "--format",
                "json",
            ],
        )
        assert res_set_json.exit_code == 0

        res_set_yaml = runner.invoke(
            app,
            [
                "cluster",
                "budget",
                "set",
                "--strategy",
                "FREE_TIER_ONLY",
                "--admin",
                "--format",
                "yaml",
            ],
        )
        assert res_set_yaml.exit_code == 0

    with patch(
        "hexaqueue_cli.commands.cluster.ops._cluster_api_request",
        side_effect=RuntimeError("conn refused"),
    ):
        res_show_err = runner.invoke(app, ["cluster", "budget", "show"])
        assert res_show_err.exit_code == 1


def test_cluster_probe_health_503_and_404_fallback() -> None:
    """Verify _probe_health handles HTTP 503 degraded and 404 /health fallback."""
    err_503 = urllib.error.HTTPError(
        url="http://127.0.0.1:8000/health/ready",
        code=503,
        msg="Service Unavailable",
        hdrs=Message(),
        fp=io.BytesIO(b'{"status": "degraded", "capacity_state": "AT_CAPACITY"}'),
    )
    with patch("urllib.request.urlopen", side_effect=err_503):
        ok, payload, _ = _probe_health("http://127.0.0.1:8000/health/ready")
        assert ok is False
        assert payload is not None
        assert payload["capacity_state"] == "AT_CAPACITY"

    err_404 = urllib.error.HTTPError(
        url="http://127.0.0.1:8000/health/ready",
        code=404,
        msg="Not Found",
        hdrs=Message(),
        fp=io.BytesIO(b""),
    )
    ok_resp = MagicMock()
    ok_resp.status = 200
    ok_resp.read.return_value = b'{"status": "ok"}'
    ok_resp.__enter__ = MagicMock(return_value=ok_resp)
    ok_resp.__exit__ = MagicMock(return_value=False)
    with patch("urllib.request.urlopen", side_effect=[err_404, ok_resp]):
        ok, payload, _ = _probe_health("http://127.0.0.1:8000/health/ready")
        assert ok is True
        assert payload == {"status": "ok"}

    with patch("urllib.request.urlopen", return_value=ok_resp):
        res = _cluster_api_request(
            "POST",
            "http://127.0.0.1:8000",
            "/v1/test",
            token="tok",
            admin_token="adm",
            payload={"a": 1},
        )
        assert res == {"status": "ok"}


def test_cluster_intake_and_notify_prefs_tables() -> None:
    """Verify intake and notify prefs commands render tables and handle errors."""
    with patch(
        "hexaqueue_cli.commands.cluster.intake_notify._cluster_api_request",
        return_value={
            "intake_paused": False,
            "user_id": "u1",
            "enabled": True,
            "run_triggers": 1,
            "job_triggers": 0,
            "ownership_scope": "mine",
            "project_ids": ["p1"],
            "owner_ids": [],
            "targets": ["ntfy://***"],
        },
    ):
        assert runner.invoke(app, ["cluster", "intake", "status"]).exit_code == 0
        assert runner.invoke(app, ["cluster", "intake", "pause"]).exit_code == 0
        assert runner.invoke(app, ["cluster", "intake", "resume"]).exit_code == 0
        assert runner.invoke(app, ["cluster", "notify", "prefs-show"]).exit_code == 0
        assert (
            runner.invoke(
                app, ["cluster", "notify", "prefs-set", "--enabled", "--scope", "mine"]
            ).exit_code
            == 0
        )

    with patch(
        "hexaqueue_cli.commands.cluster.intake_notify._cluster_api_request",
        return_value={
            "enabled": True,
            "targets": ["ntfy://t"],
            "categories": ["system"],
            "cooldown_seconds": 60,
            "delivered": True,
            "target_count": 1,
        },
    ):
        assert runner.invoke(app, ["cluster", "notify", "status"]).exit_code == 0
        assert runner.invoke(app, ["cluster", "notify", "test"]).exit_code == 0

    with patch(
        "hexaqueue_cli.commands.cluster.intake_notify._cluster_api_request",
        return_value={"delivered": False, "target_count": 0},
    ):
        assert runner.invoke(app, ["cluster", "notify", "test"]).exit_code == 0

    with patch(
        "hexaqueue_cli.commands.cluster.intake_notify._cluster_api_request",
        side_effect=RuntimeError("boom"),
    ):
        assert runner.invoke(app, ["cluster", "intake", "status"]).exit_code == 1
        assert runner.invoke(app, ["cluster", "intake", "pause"]).exit_code == 1
        assert runner.invoke(app, ["cluster", "intake", "resume"]).exit_code == 1
        assert runner.invoke(app, ["cluster", "notify", "prefs-show"]).exit_code == 1
        assert (
            runner.invoke(
                app, ["cluster", "notify", "prefs-set", "--enabled", "--scope", "mine"]
            ).exit_code
            == 1
        )
        assert runner.invoke(app, ["cluster", "notify", "status"]).exit_code == 1
        assert runner.invoke(app, ["cluster", "notify", "test"]).exit_code == 1


def test_cluster_tunnel_restart_path() -> None:
    """Verify 'hq cluster tunnel --restart' tears down and re-establishes tunnel."""
    with (
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._resolve_tunnel_target",
            return_value=("1.2.3.4", "hexaqueue-ci", None, 22, 8000),
        ),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._stop_active_tunnels"
        ) as mock_stop,
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._probe_health",
            return_value=(False, None, 0.0),
        ),
        patch("subprocess.run", return_value=MagicMock(returncode=0, stderr="")),
        patch(
            "hexaqueue_cli.commands.cluster.lifecycle._poll_health",
            return_value=(True, {"status": "ok"}, 4.2),
        ),
    ):
        res = runner.invoke(app, ["cluster", "tunnel", "--restart"])
        assert res.exit_code == 0
        mock_stop.assert_called_once()


def test_resolve_admin_target_variants() -> None:
    """Verify _resolve_admin_target resolves host, user, and key from args/env/profile."""
    with (
        patch(
            "hexaqueue_cli.commands.cluster.ssh.load_project_config",
            return_value=MagicMock(),
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.resolve_runner_config",
            return_value=MagicMock(
                host=None, ssh_user=None, ssh_key=None, admin_user=None
            ),
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.discover_and_merge_env",
            return_value={
                "HEXAQUEUE_CLUSTER_HOST": "10.0.0.5",
                "HEXAQUEUE_SSH_KEY": "~/.ssh/id_test",
            },
        ),
    ):
        h, u, k = _resolve_admin_target(profile=None, host=None, user=None, key=None)
    assert (h, u, k) == ("10.0.0.5", "ubuntu", "~/.ssh/id_test")

    with (
        patch(
            "hexaqueue_cli.commands.cluster.ssh.load_project_config",
            return_value=MagicMock(),
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.resolve_runner_config",
            return_value=MagicMock(
                host=None, ssh_user=None, ssh_key=None, admin_user=None
            ),
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.discover_and_merge_env",
            return_value={},
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._auto_select_online_host",
            return_value={"host": "10.0.0.7", "key": "/tmp/auto_k"},
        ),
    ):
        h2, u2, k2 = _resolve_admin_target(profile=None, host=None, user=None, key=None)
    assert (h2, u2, k2) == ("10.0.0.7", "ubuntu", "/tmp/auto_k")

    with (
        patch(
            "hexaqueue_cli.commands.cluster.ssh.load_project_config",
            return_value=MagicMock(),
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.resolve_runner_config",
            return_value=MagicMock(
                host=None, ssh_user=None, ssh_key=None, admin_user=None
            ),
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh.discover_and_merge_env",
            return_value={},
        ),
        patch(
            "hexaqueue_cli.commands.cluster.ssh._auto_select_online_host",
            return_value=None,
        ),
        pytest.raises(typer.Exit),
    ):
        _resolve_admin_target(profile=None, host=None, user=None, key=None)


def test_cluster_metrics_cmd_renders_table_and_json() -> None:
    """Verify 'hq cluster metrics' renders latency/worker tables, JSON, and validates window."""
    payload = {
        "window": "1h",
        "scope": "cluster",
        "pending_latency": {
            "count": 2,
            "min_s": 1.0,
            "mean_s": 2.0,
            "p50_s": 2.0,
            "p95_s": 2.9,
            "p99_s": 2.98,
            "max_s": 3.0,
        },
        "running_latency": {
            "count": 2,
            "min_s": 10.0,
            "mean_s": 20.0,
            "p50_s": 20.0,
            "p95_s": 29.0,
            "p99_s": 29.8,
            "max_s": 30.0,
        },
        "terminal": {
            "total": 2,
            "completed": 2,
            "failed": 0,
            "cancelled": 0,
            "timed_out": 0,
            "preempted": 0,
        },
        "workers": [
            {
                "worker_id": "w-1",
                "jobs_executed": 2,
                "lifetime_s": 120.0,
                "busy_s": 60.0,
                "idle_s": 60.0,
                "idle_pct": 50.0,
            }
        ],
    }
    bad_win = runner.invoke(app, ["cluster", "metrics", "--window", "5m"])
    assert bad_win.exit_code == 2

    with patch(
        "hexaqueue_cli.commands.cluster.ops._cluster_api_request",
        return_value=payload,
    ) as mock_req:
        table_res = runner.invoke(
            app,
            ["cluster", "metrics", "--window", "1h", "--admin-token", "tok"],
        )
        assert table_res.exit_code == 0
        assert "Flow Metrics" in table_res.output
        assert "w-1" in table_res.output
        assert "elevate=true" in mock_req.call_args.args[2]

        json_res = runner.invoke(
            app, ["cluster", "metrics", "--window", "1h", "--json"]
        )
        assert json_res.exit_code == 0
        assert '"window": "1h"' in json_res.output


def test_cluster_logs_cmd_table_and_json() -> None:
    """Verify hq cluster logs renders table and json output."""
    payload = {
        "enabled": True,
        "provider": "oci",
        "status_message": "Returned 1 entry/entries from OCI Logging.",
        "entries": [
            {
                "timestamp": "2026-12-14T12:00:00+00:00",
                "source": "worker_journal",
                "node_id": "worker-a1-1",
                "ip_address": None,
                "level": "INFO",
                "message": "Worker lease acquired",
                "raw_id": "log-1",
            }
        ],
    }
    with patch(
        "hexaqueue_cli.commands.cluster.ops._cluster_api_request",
        return_value=payload,
    ) as mock_req:
        table_res = runner.invoke(
            app,
            [
                "cluster",
                "logs",
                "--node",
                "worker-a1-1",
                "--source",
                "worker_journal",
                "--since",
                "1h",
                "--limit",
                "25",
            ],
        )
        assert table_res.exit_code == 0
        output = table_res.output
        assert "Infrastructure Logs (oci)" in output
        assert "Worker" in output
        assert "acquired" in output
        assert "node_id=worker-a1-1" in mock_req.call_args.args[2]

        json_res = runner.invoke(
            app,
            ["cluster", "logs", "--format", "json"],
        )
        assert json_res.exit_code == 0
        assert '"provider": "oci"' in json_res.output
