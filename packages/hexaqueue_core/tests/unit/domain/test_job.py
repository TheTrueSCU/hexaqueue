"""Tests for JobSpec domain model."""

import pytest

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState


def test_job_spec_defaults() -> None:
    """Verify JobSpec instantiation and default values."""
    job = JobSpec(id="job-1", run_id="run-1", name="echo-job", command="echo")
    assert job.id == "job-1"
    assert job.run_id == "run-1"
    assert job.name == "echo-job"
    assert job.command == "echo"
    assert job.args == []
    assert job.env == {}
    assert job.collateral_ids == []
    assert job.tags == []
    assert job.resources is not None
    assert job.state == JobState.SUBMITTED
    assert job.outcome is None
    assert job.group_path == ()


def test_job_spec_empty_validation_fails() -> None:
    """Verify JobSpec requires non-empty id and command."""
    with pytest.raises(ValueError, match="Job id cannot be empty"):
        JobSpec(id="  ", run_id="run-1", name="invalid", command="echo")

    with pytest.raises(ValueError, match="Job command cannot be empty"):
        JobSpec(id="job-1", run_id="run-1", name="invalid", command="   ")


def test_job_spec_group_path_validation() -> None:
    """Verify group_path stores clean hierarchy segments and rejects traversal or blanks."""
    grouped = JobSpec(
        id="job-g1",
        run_id="run-1",
        name="grouped",
        command="echo ok",
        group_path=("packages", "core"),
    )
    gp = grouped.group_path
    assert gp == ("packages", "core")

    for bad_path in [("",), ("  ",), ("ok", "."), ("ok", ".."), ("a/b",), ("a\\b",)]:
        with pytest.raises(ValueError, match="Invalid group_path segment"):
            JobSpec(
                id="job-bad",
                run_id="run-1",
                name="bad",
                command="echo bad",
                group_path=bad_path,
            )


def test_job_spec_timeout_and_deadline_roundtrip() -> None:
    """Verify optional timeout_seconds and deadline_at serialize and validate cleanly."""
    from datetime import UTC, datetime

    deadline = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    job = JobSpec(
        id="job-t1",
        run_id="run-1",
        name="timed",
        command="echo ok",
        timeout_seconds=300,
        deadline_at=deadline,
    )
    assert job.timeout_seconds == 300
    assert job.deadline_at == deadline
    reloaded = JobSpec.model_validate_json(job.model_dump_json())
    assert reloaded.timeout_seconds == 300
    assert reloaded.deadline_at == deadline

    with pytest.raises(ValueError, match="greater than or equal to 1"):
        JobSpec(
            id="job-t0",
            run_id="run-1",
            name="bad-timeout",
            command="echo bad",
            timeout_seconds=0,
        )


def test_job_spec_has_timeout() -> None:
    """Verify JobSpec.has_timeout reflects timeout_seconds presence."""
    no_timeout = JobSpec(id="j1", run_id="r1", name="n1", command="echo 1")
    with_timeout = JobSpec(
        id="j2", run_id="r1", name="n2", command="echo 2", timeout_seconds=30
    )
    assert no_timeout.has_timeout is False
    assert with_timeout.has_timeout is True
