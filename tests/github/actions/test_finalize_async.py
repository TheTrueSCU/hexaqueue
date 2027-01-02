"""Hermetic tests for ``.github/actions/finalize-async/action.yml``.

Notes/Architectural Intent:
    Executes the composite action's bash step against a stubbed ``gh`` CLI
    binary in ``tmp_path`` to verify ADR-009 Part 1 job verification, Commit
    Status posting, ``GITHUB_OUTPUT``, and ``GITHUB_STEP_SUMMARY`` without
    requiring live GitHub API access.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from hexaqual.adapters.workspace import get_repo_root


def _run_finalize_async(
    tmp_path: Path,
    *,
    hq_status: str,
    gh_failed_jobs: int = 0,
    jobs_responses: list[str] | None = None,
    run_conclusion: str = "success",
    pr_number: str = "",
    pr_head_sha: str = "",
    verify_part1: str = "true",
    status_context: str = "ci-success",
    poll_interval: str = "0",
    poll_timeout: str = "2",
) -> tuple[subprocess.CompletedProcess[str], dict[str, str], str, list[str]]:
    repo_root = get_repo_root()
    action_yml = repo_root / ".github" / "actions" / "finalize-async" / "action.yml"
    data = yaml.safe_load(action_yml.read_text(encoding="utf-8"))
    raw_script = str(data["runs"]["steps"][0]["run"])
    script = raw_script.replace("${{ github.repository }}", "TheTrueSCU/hexaqueue")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    gh_calls_log = tmp_path / "gh_calls.log"
    jobs_idx_file = tmp_path / "jobs_idx"
    jobs_idx_file.write_text("0", encoding="utf-8")
    responses = jobs_responses or [f"0 {gh_failed_jobs}"]
    json_responses: list[str] = []
    for resp in responses:
        in_prog_str, failed_str = resp.split()
        in_prog = int(in_prog_str)
        failed = int(failed_str)
        jobs: list[dict[str, object]] = [
            {
                "name": "CI Success (All Required Checks)",
                "status": "in_progress",
                "conclusion": None,
            },
            {"name": "ci-success", "status": "queued", "conclusion": None},
            {"name": "ok-job", "status": "completed", "conclusion": "success"},
            {"name": "skip-job", "status": "completed", "conclusion": "skipped"},
        ]
        for idx in range(in_prog):
            jobs.append(
                {
                    "name": f"running-{idx}",
                    "status": "in_progress",
                    "conclusion": None,
                }
            )
        for idx in range(max(0, failed - in_prog)):
            jobs.append(
                {
                    "name": f"failed-{idx}",
                    "status": "completed",
                    "conclusion": "failure",
                }
            )
        json_responses.append(json.dumps([{"jobs": jobs}]))
    responses_file = tmp_path / "jobs_responses.txt"
    responses_file.write_text("\n".join(json_responses) + "\n", encoding="utf-8")

    fake_gh = bin_dir / "gh"
    fake_gh.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
echo "$*" >> "{gh_calls_log}"
if [[ "$*" == *"/jobs"* ]]; then
  idx=$(cat "{jobs_idx_file}")
  next_idx=$((idx + 1))
  echo "$next_idx" > "{jobs_idx_file}"
  line=$(sed -n "$((idx + 1))p" "{responses_file}")
  if [ -z "$line" ]; then
    line=$(tail -n 1 "{responses_file}")
  fi
  echo "$line"
  exit 0
fi
if [[ "$*" == *"actions/runs/123456 "* ]]; then
  echo "{run_conclusion} {pr_number}"
  exit 0
fi
if [[ "$*" == *"/pulls/"* ]]; then
  echo "{pr_head_sha}"
  exit 0
fi
exit 0
""",
        encoding="utf-8",
    )
    fake_gh.chmod(0o755)

    gh_output = tmp_path / "github_output"
    gh_summary = tmp_path / "github_summary"
    gh_output.write_text("", encoding="utf-8")
    gh_summary.write_text("", encoding="utf-8")

    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "GITHUB_ACTION_PATH": str(action_yml.parent),
        "GITHUB_REPOSITORY": "TheTrueSCU/hexaqueue",
        "GH_TOKEN": "ghs_test_token",
        "GH_RUN_ID": "123456",
        "HEAD_SHA": "a" * 40,
        "HQ_RUN_ID": "run-async-1",
        "HQ_STATUS": hq_status,
        "STATUS_CONTEXT": status_context,
        "VERIFY_PART1": verify_part1,
        "INPUT_PR": pr_number,
        "POLL_INTERVAL_SECONDS": poll_interval,
        "POLL_TIMEOUT_SECONDS": poll_timeout,
        "GITHUB_OUTPUT": str(gh_output),
        "GITHUB_STEP_SUMMARY": str(gh_summary),
    }

    res = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    outputs: dict[str, str] = {}
    for line in gh_output.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            outputs[k] = v
    summary_text = gh_summary.read_text(encoding="utf-8")
    calls = (
        gh_calls_log.read_text(encoding="utf-8").splitlines()
        if gh_calls_log.is_file()
        else []
    )
    return res, outputs, summary_text, calls


@pytest.mark.parametrize(
    ("hq_status", "gh_failed_jobs", "expected_rc", "expected_state"),
    [
        ("COMPLETED", 0, 0, "success"),
        ("SUCCEEDED", 0, 0, "success"),
        ("FAILED", 0, 1, "failure"),
        ("COMPLETED", 2, 1, "failure"),
    ],
)
def test_finalize_async_verifies_part1_and_posts_commit_status(
    tmp_path: Path,
    hq_status: str,
    gh_failed_jobs: int,
    expected_rc: int,
    expected_state: str,
) -> None:
    """Verify finalize-async gates on both Part 1 jobs and Hexaqueue status."""
    res, outputs, summary, calls = _run_finalize_async(
        tmp_path,
        hq_status=hq_status,
        gh_failed_jobs=gh_failed_jobs,
    )
    assert res.returncode == expected_rc
    assert outputs["final_state"] == expected_state
    assert outputs["failed_jobs"] == str(gh_failed_jobs)
    assert "Async CI Finalization (ADR-009)" in summary
    assert any(
        "--paginate" in c and "--slurp" in c and "actions/runs/123456/jobs" in c
        for c in calls
    )
    assert any(
        f"state={expected_state}" in c and "context=ci-success" in c for c in calls
    )


def test_finalize_async_skips_cancelled_hexaqueue_run(tmp_path: Path) -> None:
    """Verify HQ_STATUS=CANCELLED exits 0 without posting a commit status."""
    res, outputs, summary, calls = _run_finalize_async(
        tmp_path,
        hq_status="CANCELLED",
    )
    assert res.returncode == 0
    assert outputs["final_state"] == "skipped"
    assert outputs["failed_jobs"] == "0"
    assert "skipped" in summary
    assert calls == []


def test_finalize_async_skips_cancelled_github_run(tmp_path: Path) -> None:
    """Verify a cancelled originating GitHub run exits 0 without posting status."""
    res, outputs, summary, calls = _run_finalize_async(
        tmp_path,
        hq_status="COMPLETED",
        run_conclusion="cancelled",
    )
    assert res.returncode == 0
    assert outputs["final_state"] == "skipped"
    assert outputs["failed_jobs"] == "0"
    assert "cancelled/superseded" in summary
    assert any("actions/runs/123456 " in c for c in calls)
    assert not any("statuses/" in c for c in calls)


def test_finalize_async_skips_superseded_pr_head_sha(tmp_path: Path) -> None:
    """Verify superseded PR commits exit 0 without posting a commit status."""
    res, outputs, summary, calls = _run_finalize_async(
        tmp_path,
        hq_status="PARTIALLY_FAILED",
        pr_number="277",
        pr_head_sha="b" * 40,
    )
    assert res.returncode == 0
    assert outputs["final_state"] == "skipped"
    assert outputs["failed_jobs"] == "0"
    assert "superseded" in summary
    assert any("pulls/277" in c for c in calls)
    assert not any("statuses/" in c for c in calls)


def test_finalize_async_waits_for_in_progress_sibling_jobs(tmp_path: Path) -> None:
    """Verify finalize-async polls until in-progress sibling jobs complete."""
    res, outputs, _summary, calls = _run_finalize_async(
        tmp_path,
        hq_status="COMPLETED",
        jobs_responses=["1 1", "1 1", "0 0"],
        poll_interval="0",
        poll_timeout="5",
    )
    assert res.returncode == 0
    assert outputs["final_state"] == "success"
    assert outputs["failed_jobs"] == "0"
    job_calls = [c for c in calls if "/jobs" in c]
    assert len(job_calls) == 3
    assert any("statuses/" in c and "state=success" in c for c in calls)


def test_finalize_async_times_out_on_stuck_sibling_jobs(tmp_path: Path) -> None:
    """Verify polling timeout posts pending instead of misreporting in-progress jobs as failed (#399)."""
    res, outputs, _summary, calls = _run_finalize_async(
        tmp_path,
        hq_status="COMPLETED",
        jobs_responses=["1 0", "1 0"],
        poll_interval="1",
        poll_timeout="1",
    )
    assert res.returncode == 0
    assert outputs["final_state"] == "pending"
    assert outputs["failed_jobs"] == "0"
    assert outputs["timed_out"] == "true"
    assert any("statuses/" in c and "state=pending" in c for c in calls)


def test_finalize_async_skips_part1_query_when_disabled(tmp_path: Path) -> None:
    """Verify verify-part1-jobs=false posts Commit Status without querying jobs."""
    res, outputs, _summary, calls = _run_finalize_async(
        tmp_path,
        hq_status="COMPLETED",
        gh_failed_jobs=99,
        verify_part1="false",
    )
    assert res.returncode == 0
    assert outputs["final_state"] == "success"
    assert outputs["failed_jobs"] == "0"
    assert not any("/jobs" in c for c in calls)
    assert any("statuses/" in c and "state=success" in c for c in calls)


def test_finalize_async_posts_target_url_and_slice_failure_detail(
    tmp_path: Path,
) -> None:
    """Verify failure description includes first failing slice and target_url."""
    import json
    import subprocess

    script = (
        Path(__file__).resolve().parents[3]
        / ".github"
        / "scripts"
        / "finalize_async.sh"
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    calls_log = tmp_path / "calls.log"
    gh_mock = fake_bin / "gh"
    gh_mock.write_text(
        f'#!/usr/bin/env bash\necho "$*" >> "{calls_log}"\n',
        encoding="utf-8",
    )
    gh_mock.chmod(0o755)
    out_file = tmp_path / "out"
    sum_file = tmp_path / "summary.md"
    out_file.touch()
    sum_file.touch()
    slices = json.dumps(
        [
            {"id": "slice-ok", "status": "COMPLETED", "duration_seconds": 10},
            {
                "id": "slice-bad",
                "status": "FAILED",
                "duration_seconds": 120,
                "error": "Timeout after 2400s",
            },
        ]
    )
    env = {
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "GITHUB_REPOSITORY": "TheTrueSCU/hexaqueue",
        "HEAD_SHA": "abc1234567890",
        "HQ_RUN_ID": "run-42",
        "HQ_STATUS": "FAILED",
        "HQ_SUMMARY": "1/2 slices failed",
        "HQ_DETAILS_URL": "https://hq.example.com/runs/run-42",
        "HQ_RESULTS_JSON": slices,
        "STATUS_CONTEXT": "ci-success",
        "VERIFY_PART1": "false",
        "GITHUB_OUTPUT": str(out_file),
        "GITHUB_STEP_SUMMARY": str(sum_file),
    }
    res = subprocess.run(
        ["bash", str(script)], env=env, check=False, capture_output=True
    )
    assert res.returncode == 1
    calls = calls_log.read_text(encoding="utf-8")
    assert "target_url=https://hq.example.com/runs/run-42" in calls
    assert "slice-bad: Timeout after 2400s" in calls
    summary = sum_file.read_text(encoding="utf-8")
    assert "1/2 slices failed" in summary
    assert "https://hq.example.com/runs/run-42" in summary
