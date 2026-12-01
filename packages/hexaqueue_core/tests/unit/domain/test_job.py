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
