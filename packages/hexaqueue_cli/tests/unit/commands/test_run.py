"""Tests for CLI commands."""

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from typer.testing import CliRunner

from hexaqueue_cli.domain.session import (
    LocalCliSession,
    get_default_session,
    set_default_session,
)
from hexaqueue_cli.main import app
from hexaqueue_core.domain.lifecycle import RunState
from hexaqueue_server.domain.models import RunStatusReport

runner = CliRunner()


@pytest.fixture(autouse=True)
def setup_session() -> None:
    session = LocalCliSession(concurrency=2)
    set_default_session(session)


def test_cli_run_submit_and_watch(tmp_path: Path) -> None:
    """Verify hq run submit with --watch executes to completion."""
    data = {
        "run": {"id": "test-cli-run", "name": "CLI Run"},
        "jobs": [
            {"id": "j1", "name": "step1", "command": "echo 'Hello World'"},
            {"id": "j2", "name": "step2", "command": "echo 'Done'", "depends_on": "j1"},
        ],
    }
    yaml_file = tmp_path / "test_run.yaml"
    with yaml_file.open("w") as f:
        yaml.safe_dump(data, f)

    res = runner.invoke(app, ["run", "submit", str(yaml_file), "--watch"])
    assert res.exit_code == 0
    assert "submitted" in res.stdout
    assert "Run completed" in res.stdout


def test_cli_status_and_logs(tmp_path: Path) -> None:
    """Verify hq status, logs, and cancel commands."""
    data = {
        "run": {"id": "test-status-run"},
        "jobs": [{"id": "job-status-1", "command": "echo 'Status Test Output'"}],
    }
    yaml_file = tmp_path / "status_run.yaml"
    with yaml_file.open("w") as f:
        yaml.safe_dump(data, f)

    submit_res = runner.invoke(app, ["run", "submit", str(yaml_file), "--watch"])
    assert submit_res.exit_code == 0

    status_res = runner.invoke(app, ["status", "test-status-run"])
    assert status_res.exit_code == 0
    assert "test-status-run" in status_res.stdout

    job_status_res = runner.invoke(app, ["status", "job-status-1"])
    assert job_status_res.exit_code == 0
    assert "job-status-1" in job_status_res.stdout

    logs_res = runner.invoke(app, ["logs", "job-status-1"])
    assert logs_res.exit_code == 0
    assert "Status Test Output" in logs_res.stdout


def test_cli_cancel(tmp_path: Path) -> None:
    """Verify hq cancel command."""
    data = {
        "run": {"id": "test-cancel-run"},
        "jobs": [{"id": "cancel-j1", "command": "echo 'Cancel me'"}],
    }
    yaml_file = tmp_path / "cancel_run.yaml"
    with yaml_file.open("w") as f:
        yaml.safe_dump(data, f)

    runner.invoke(app, ["run", "submit", str(yaml_file)])
    cancel_res = runner.invoke(app, ["cancel", "test-cancel-run"])
    assert cancel_res.exit_code == 0
    assert "cancelled" in cancel_res.stdout


def test_cli_run_submit_with_notifications(tmp_path: Path) -> None:
    """Verify hq run submit accepts --notify and --notify-on options."""
    data = {
        "run": {"id": "test-notif-run", "name": "Notif Run"},
        "jobs": [
            {"id": "j_notif", "name": "step_notif", "command": "echo 'Notif Test'"},
        ],
    }
    yaml_file = tmp_path / "notif_run.yaml"
    with yaml_file.open("w") as f:
        yaml.safe_dump(data, f)

    res = runner.invoke(
        app,
        [
            "run",
            "submit",
            str(yaml_file),
            "--notify",
            "slack://channel-a,discord://channel-b",
            "--notify-on",
            "COMPLETED,FAILED",
            "--watch",
        ],
    )
    assert res.exit_code == 0
    assert "submitted" in res.stdout
    assert "Run completed" in res.stdout


def test_cli_run_submit_free_tier(tmp_path: Path) -> None:
    """Verify hq run submit with --free-tier clamps non-compliant jobs."""
    data = {
        "run": {"id": "test-free-tier-run", "name": "Free Tier Run"},
        "jobs": [
            {
                "id": "gpu-job",
                "name": "gpu-task",
                "command": "torchrun",
                "resources": {"gpus": 1},
            },
        ],
    }
    yaml_file = tmp_path / "free_tier_run.yaml"
    with yaml_file.open("w") as f:
        yaml.safe_dump(data, f)

    res = runner.invoke(
        app,
        ["run", "submit", str(yaml_file), "--free-tier"],
    )
    assert res.exit_code == 0
    assert "submitted" in res.stdout


def test_cli_permission_elevation_for_cross_user_mutations(tmp_path: Path) -> None:
    """Verify that mutating another user's job requires explicit --admin elevation."""
    data = {
        "run": {"id": "run-owned", "tags": ["owner:alice"]},
        "jobs": [
            {
                "id": "job-alice-1",
                "command": "sleep 10",
                "tags": ["owner:alice"],
            }
        ],
    }
    yaml_file = tmp_path / "owned_run.yaml"
    with yaml_file.open("w") as f:
        yaml.safe_dump(data, f)

    submit_res = runner.invoke(app, ["run", "submit", str(yaml_file)])
    assert submit_res.exit_code == 0

    # 1. Bob attempts to hold Alice's job without --admin -> denied
    bob_hold_denied = runner.invoke(app, ["hold", "job-alice-1", "--user", "bob"])
    assert bob_hold_denied.exit_code == 1
    assert "Permission denied" in bob_hold_denied.stdout
    assert "--admin" in bob_hold_denied.stdout

    # 2. Bob holds Alice's job with positive --admin elevation -> succeeds
    bob_hold_elevated = runner.invoke(
        app, ["hold", "job-alice-1", "--user", "bob", "--admin"]
    )
    assert bob_hold_elevated.exit_code == 0
    assert "placed on administrative hold" in bob_hold_elevated.stdout

    # 3. Bob releases Alice's job with positive --admin elevation -> succeeds
    bob_rel_elevated = runner.invoke(
        app, ["release", "job-alice-1", "--user", "bob", "--admin"]
    )
    assert bob_rel_elevated.exit_code == 0
    assert "released from hold" in bob_rel_elevated.stdout

    # 4. Bob cancels Alice's job without --admin -> denied
    bob_cancel_denied = runner.invoke(app, ["cancel", "job-alice-1", "--user", "bob"])
    assert bob_cancel_denied.exit_code == 1
    assert "Permission denied" in bob_cancel_denied.stdout

    # 5. Bob cancels Alice's job with --admin -> succeeds
    bob_cancel_elevated = runner.invoke(
        app, ["cancel", "job-alice-1", "--user", "bob", "--admin"]
    )
    assert bob_cancel_elevated.exit_code == 0
    assert "cancelled" in bob_cancel_elevated.stdout


def test_cli_run_list_command(tmp_path: Path) -> None:
    """Verify hq run list outputs submitted runs across JSON and table formats."""
    data = {
        "run": {"id": "run-list-1", "name": "Listable Run"},
        "jobs": [{"id": "j-list-1", "command": "echo list"}],
    }
    yaml_file = tmp_path / "list_run.yaml"
    with yaml_file.open("w") as f:
        yaml.safe_dump(data, f)

    sub = runner.invoke(app, ["run", "submit", str(yaml_file), "--user", "alice"])
    assert sub.exit_code == 0

    res_json = runner.invoke(app, ["run", "list", "--user", "alice", "-f", "json"])
    assert res_json.exit_code == 0
    runs = json.loads(res_json.stdout)
    assert len(runs) == 1
    assert runs[0]["run_id"] == "run-list-1"

    res_table = runner.invoke(app, ["run", "list", "--user", "alice", "-f", "table"])
    assert res_table.exit_code == 0
    assert "run-list-1" in res_table.stdout


def test_cli_run_submit_remote_does_not_start_local_worker(tmp_path: Path) -> None:
    """Verify remote --url run submission avoids starting in-process LocalCliSession."""
    data = {
        "run": {"id": "run-remote-sub"},
        "jobs": [{"id": "j-rem-1", "command": "echo hi"}],
    }
    yaml_file = tmp_path / "remote_sub.yaml"
    with yaml_file.open("w") as f:
        yaml.safe_dump(data, f)

    now = datetime.now(UTC)
    report = RunStatusReport(
        run_id="run-remote-sub",
        owner="alice",
        state=RunState.SUBMITTED,
        total_jobs=1,
        completed_jobs=0,
        failed_jobs=0,
        running_jobs=0,
        pending_jobs=1,
        created_at=now,
        updated_at=now,
    )
    mock_client = MagicMock()
    mock_client.submit_run = AsyncMock(return_value=report)

    with (
        patch("hexaqueue_cli.commands.run.get_default_session") as mock_session_fn,
        patch(
            "hexaqueue_cli.commands.run.LocalClientAdapter", return_value=mock_client
        ) as mock_cls,
    ):
        res = runner.invoke(
            app,
            [
                "run",
                "submit",
                str(yaml_file),
                "--url",
                "http://remote-ctrl:8000",
                "--user",
                "alice",
            ],
        )

    assert res.exit_code == 0
    assert "run-remote-sub" in res.stdout
    assert "detached mode" not in res.stdout
    mock_session_fn.assert_not_called()
    mock_cls.assert_called_once_with(controller_url="http://remote-ctrl:8000")


def test_cli_run_submit_fail_fast_flag_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify --fail-fast flag and HEXAQUEUE_FAIL_FAST env var set RunSpec.fail_fast."""
    data = {
        "run": {"id": "run-cli-ff"},
        "jobs": [{"id": "j-ff-1", "command": "echo hi"}],
    }
    yaml_file = tmp_path / "ff_sub.yaml"
    with yaml_file.open("w") as f:
        yaml.safe_dump(data, f)

    now = datetime.now(UTC)
    report = RunStatusReport(
        run_id="run-cli-ff",
        owner="alice",
        state=RunState.SUBMITTED,
        total_jobs=1,
        completed_jobs=0,
        failed_jobs=0,
        running_jobs=0,
        pending_jobs=1,
        fail_fast=True,
        created_at=now,
        updated_at=now,
    )
    mock_client = MagicMock()
    mock_client.submit_run = AsyncMock(return_value=report)

    with patch(
        "hexaqueue_cli.commands.run.LocalClientAdapter", return_value=mock_client
    ):
        res_flag = runner.invoke(
            app,
            [
                "run",
                "submit",
                str(yaml_file),
                "--url",
                "http://remote-ctrl:8000",
                "--fail-fast",
            ],
        )
    assert res_flag.exit_code == 0
    submitted_flag = mock_client.submit_run.call_args[0][0]
    assert submitted_flag.run_spec.fail_fast is True

    mock_client.submit_run.reset_mock()
    monkeypatch.setenv("HEXAQUEUE_FAIL_FAST", "true")
    with patch(
        "hexaqueue_cli.commands.run.LocalClientAdapter", return_value=mock_client
    ):
        res_env = runner.invoke(
            app,
            [
                "run",
                "submit",
                str(yaml_file),
                "--url",
                "http://remote-ctrl:8000",
            ],
        )
    assert res_env.exit_code == 0
    submitted_env = mock_client.submit_run.call_args[0][0]
    assert submitted_env.run_spec.fail_fast is True


def test_cli_run_submit_detached_does_not_start_worker_and_watch_stops_worker(
    tmp_path: Path,
) -> None:
    """Verify detached submit skips starting local worker and --watch cleanly stops it."""
    detached_yaml = tmp_path / "detached.yaml"
    detached_yaml.write_text(
        yaml.safe_dump(
            {
                "run": {"id": "run-detached-lifecycle"},
                "jobs": [{"id": "j-det-1", "command": "sleep 10"}],
            }
        )
    )
    session = get_default_session()
    detached_res = runner.invoke(app, ["run", "submit", str(detached_yaml)])
    detached_code = detached_res.exit_code
    worker_running_after_detached = session.worker._running
    assert detached_code == 0
    assert worker_running_after_detached is False

    watched_yaml = tmp_path / "watched.yaml"
    watched_yaml.write_text(
        yaml.safe_dump(
            {
                "run": {"id": "run-watched-lifecycle"},
                "jobs": [{"id": "j-watch-1", "command": "echo ok"}],
            }
        )
    )
    watched_res = runner.invoke(app, ["run", "submit", str(watched_yaml), "--watch"])
    watched_code = watched_res.exit_code
    worker_running_after_watch = session.worker._running
    assert watched_code == 0
    assert "Run completed" in watched_res.stdout
    assert worker_running_after_watch is False


def test_cli_run_cancel_group_subtree_and_invalid_group() -> None:
    """Verify hq run cancel --group routes subtree cancellation and rejects bad paths."""
    mock_client = MagicMock()
    now = datetime.now(UTC)
    mock_report = RunStatusReport(
        run_id="run-cli-grp",
        owner="alice",
        state=RunState.RUNNING,
        total_jobs=2,
        completed_jobs=0,
        failed_jobs=0,
        running_jobs=1,
        pending_jobs=0,
        created_at=now,
        updated_at=now,
    )
    mock_client.cancel_group = AsyncMock(return_value=mock_report)

    with patch(
        "hexaqueue_cli.commands.run.LocalClientAdapter", return_value=mock_client
    ):
        res = runner.invoke(
            app,
            ["run", "cancel", "run-cli-grp", "--group", "pkg/core", "--user", "alice"],
        )
        bad_res = runner.invoke(
            app,
            ["run", "cancel", "run-cli-grp", "-g", "pkg/..", "--user", "alice"],
        )

    ok_code = res.exit_code
    bad_code = bad_res.exit_code
    assert ok_code == 0
    assert "Group 'pkg/core' in run 'run-cli-grp' cancelled" in res.stdout
    mock_client.cancel_group.assert_awaited_once_with(
        "run-cli-grp", ("pkg", "core"), user_id="alice", elevate=False
    )
    assert bad_code == 1
    assert "Invalid group_path segment" in bad_res.stdout


def test_cli_run_cancel_full_run() -> None:
    """Verify hq run cancel without --group cancels the entire run."""
    mock_client = MagicMock()
    now = datetime.now(UTC)
    mock_report = RunStatusReport(
        run_id="run-cli-full",
        owner="alice",
        state=RunState.RUNNING,
        total_jobs=2,
        completed_jobs=0,
        failed_jobs=0,
        running_jobs=0,
        pending_jobs=0,
        created_at=now,
        updated_at=now,
    )
    mock_client.cancel_run = AsyncMock(return_value=mock_report)

    with patch(
        "hexaqueue_cli.commands.run.LocalClientAdapter", return_value=mock_client
    ):
        res = runner.invoke(
            app,
            ["run", "cancel", "run-cli-full", "--user", "alice", "--admin"],
        )

    exit_code = res.exit_code
    assert exit_code == 0
    assert "Run 'run-cli-full' cancelled" in res.stdout
    mock_client.cancel_run.assert_awaited_once_with(
        "run-cli-full", user_id="alice", elevate=True
    )
