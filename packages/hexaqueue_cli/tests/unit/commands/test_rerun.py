"""Unit tests for ``hq rerun`` CLI subcommands."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

from typer.testing import CliRunner

from hexaqueue_cli.main import app
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState, JobStatus, RunState
from hexaqueue_server.domain.models import RunStatusReport

runner = CliRunner()


def test_cli_rerun_job_success() -> None:
    """Verify ``hq rerun job <job_id>`` invokes client.rerun_job and prints summary."""
    job = JobSpec(
        id="job-1",
        run_id="run-1",
        name="unit",
        command="echo ok",
        retry_count=1,
        status=JobStatus(state=JobState.PENDING),
    )
    mock_client = MagicMock()
    mock_client.rerun_job = AsyncMock(return_value=job)

    with patch(
        "hexaqueue_cli.commands.rerun.LocalClientAdapter", return_value=mock_client
    ):
        result = runner.invoke(app, ["rerun", "job", "job-1", "--user", "alice"])

    assert result.exit_code == 0
    assert "job-1" in result.stdout
    assert "attempt 2" in result.stdout
    mock_client.rerun_job.assert_awaited_once_with(
        "job-1", user_id="alice", elevate=False
    )


def test_cli_rerun_run_failed_only() -> None:
    """Verify ``hq rerun run <run_id> --failed-only`` passes failed_only=True."""
    report = RunStatusReport(
        run_id="run-1",
        state=RunState.RUNNING,
        total_jobs=3,
        completed_jobs=2,
        failed_jobs=0,
        running_jobs=0,
        pending_jobs=1,
        created_at=datetime.now(UTC),
    )
    mock_client = MagicMock()
    mock_client.rerun_run = AsyncMock(return_value=report)

    with patch(
        "hexaqueue_cli.commands.rerun.LocalClientAdapter", return_value=mock_client
    ):
        result = runner.invoke(
            app, ["rerun", "run", "run-1", "--failed-only", "--admin"]
        )

    assert result.exit_code == 0
    assert "run-1" in result.stdout
    assert "failed jobs in run" in result.stdout
    mock_client.rerun_run.assert_awaited_once_with(
        "run-1", failed_only=True, user_id="default", elevate=True
    )


def test_cli_rerun_job_error_exits_nonzero() -> None:
    """Verify ``hq rerun job`` exits with code 1 when controller raises."""
    mock_client = MagicMock()
    mock_client.rerun_job = AsyncMock(side_effect=RuntimeError("Job not found"))

    with patch(
        "hexaqueue_cli.commands.rerun.LocalClientAdapter", return_value=mock_client
    ):
        result = runner.invoke(app, ["rerun", "job", "missing-job"])

    assert result.exit_code == 1
    assert "Error rerunning job" in result.stdout
