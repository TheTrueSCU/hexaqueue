"""GitHub Actions helper to re-enqueue failed jobs in an existing Hexaqueue run.

Notes/Architectural Intent:
    Used when ``github.run_attempt > 1`` and ``cluster-probe`` was skipped
    (indicating GitHub Actions ``Re-run failed jobs`` rather than ``Re-run all jobs``).
    Targets the originating attempt's ``run_id`` without duplicating ``-attempt-<n>``
    suffixes, invokes ``hq rerun run <run_id> --failed-only``, and polls until
    completion in ``sync`` mode (or returns immediately in ``async`` mode).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

_DUPLICATE_ATTEMPT_RE = re.compile(r"(-attempt-\d+)(?:-attempt-\d+)+")


def canonicalize_run_id(run_id: str) -> str:
    """Collapse any accidental duplicate ``-attempt-<n>`` suffixes in ``run_id``.

    Args:
        run_id: Raw Hexaqueue run identifier.

    Returns:
        Canonicalized ``run_id`` with at most one ``-attempt-<n>`` segment.
    """
    return _DUPLICATE_ATTEMPT_RE.sub(r"\1", run_id.strip())


def _write_github_output(name: str, value: str) -> None:
    """Append ``name=value`` to ``GITHUB_OUTPUT`` when running in GitHub Actions."""
    out_path = os.environ.get("GITHUB_OUTPUT", "").strip()
    if not out_path:
        return
    with Path(out_path).open("a", encoding="utf-8") as handle:
        handle.write(f"{name}={value}\n")


def _append_step_summary(markdown: str) -> None:
    """Append Markdown content to ``GITHUB_STEP_SUMMARY`` when set."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    with Path(summary_path).open("a", encoding="utf-8") as handle:
        handle.write(markdown.rstrip() + "\n\n")


def _fetch_run_jobs(run_id: str) -> list[dict[str, Any]]:
    """Best-effort fetch of JobSpec records for ``run_id`` via ``hq jobs``."""
    res = subprocess.run(
        _hq_cmd("jobs", "--run-id", run_id, "--format", "json"),
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return []
    try:
        parsed = json.loads(res.stdout)
    except json.JSONDecodeError:
        return []
    if isinstance(parsed, dict) and isinstance(parsed.get("jobs"), list):
        return [j for j in parsed["jobs"] if isinstance(j, dict)]
    if isinstance(parsed, list):
        return [j for j in parsed if isinstance(j, dict)]
    return []


def _format_chronology_markdown(run_id: str, jobs: list[dict[str, Any]]) -> str:
    """Render a chronological Markdown table of rerun attempts and outcomes."""
    rows: list[str] = []
    for job in jobs:
        job_label = str(job.get("name") or job.get("id") or "unknown")
        events = job.get("lifecycle_events") or []
        retry_count = int(job.get("retry_count") or 0)
        if not isinstance(events, list) or not events:
            status = job.get("status") or {}
            state = str(status.get("state") or "UNKNOWN")
            outcome = str(status.get("outcome") or "-")
            reason = str(status.get("reason") or "-")
            rows.append(
                f"| `{job_label}` | {retry_count + 1} | `{state}` | `{outcome}` | - | {reason} |"
            )
            continue

        attempt = 1
        for idx, ev in enumerate(events):
            if not isinstance(ev, dict):
                continue
            state = str(ev.get("state") or "")
            outcome = ev.get("outcome")
            reason = str(ev.get("reason") or "-")
            ts = str(ev.get("timestamp") or "-")[:19].replace("T", " ")
            is_terminal = state in ("DONE", "BLOCKED") or outcome is not None
            is_last = idx == len(events) - 1
            if is_terminal or is_last:
                rows.append(
                    f"| `{job_label}` | {attempt} | `{state}` | `{outcome or '-'}` | `{ts}` | {reason} |"
                )
            if is_terminal:
                attempt += 1

    if not rows:
        return ""
    header = (
        f"#### Rerun Chronology (`{run_id}`)\n\n"
        "| Job | Attempt | State | Outcome | Timestamp (UTC) | Reason |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
    )
    return header + "\n".join(rows)


def _hq_cmd(*args: str) -> list[str]:
    """Build command invocation using ``uv run hq`` if available, else ``hq``."""
    if shutil.which("uv"):
        return ["uv", "run", "hq", *args]
    return ["hq", *args]


def rerun_failed_jobs(
    run_id: str,
    *,
    mode: str = "sync",
    probe_attempt: str | None = None,
    run_attempt: int | None = None,
    poll_interval_seconds: float = 10.0,
    timeout_seconds: float = 3300.0,
) -> int:
    """Invoke ``hq rerun run <run_id> --failed-only`` and optionally wait for completion.

    Args:
        run_id: Originating Hexaqueue run identifier.
        mode: Execution mode (``sync`` or ``async``).
        probe_attempt: Attempt number on which ``cluster-probe`` last executed.
        run_attempt: Current GitHub Actions ``github.run_attempt`` number.
        poll_interval_seconds: Seconds between status polls in ``sync`` mode.
        timeout_seconds: Maximum seconds to wait in ``sync`` mode.

    Returns:
        Process exit code (0 on success or graceful fallback, non-zero on failure).
    """
    effective_attempt = (
        run_attempt
        if run_attempt is not None
        else int(os.environ.get("GITHUB_RUN_ATTEMPT", "1") or "1")
    )
    if effective_attempt <= 1 or (
        probe_attempt is not None and probe_attempt.strip() == str(effective_attempt)
    ):
        _write_github_output("reran", "false")
        return 0

    target_run_id = canonicalize_run_id(run_id)
    if not target_run_id:
        _write_github_output("reran", "false")
        return 0

    res = subprocess.run(
        _hq_cmd("rerun", "run", target_run_id, "--failed-only", "--format", "json"),
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        combined = f"{res.stdout}\n{res.stderr}".lower()
        if "not found" in combined:
            sys.stdout.write(
                f"Run '{target_run_id}' not found on controller; falling back to normal execution.\n"
            )
            _write_github_output("reran", "false")
            _append_step_summary(
                f"> [!WARNING]\n> **Hexaqueue Rerun Fallback**: Run `{target_run_id}` was not found on the controller; falling back to full execution."
            )
            return 0
        sys.stderr.write(
            f"Failed to rerun '{target_run_id}': {res.stderr or res.stdout}\n"
        )
        _write_github_output("reran", "false")
        return res.returncode

    _write_github_output("reran", "true")
    sys.stdout.write(f"Re-enqueued failed jobs in run '{target_run_id}'.\n")

    rerun_info = ""
    if res.stdout.strip():
        try:
            rerun_data = json.loads(res.stdout)
            if isinstance(rerun_data, dict):
                pending = rerun_data.get("pending_jobs")
                total = rerun_data.get("total_jobs")
                if pending is not None and total is not None:
                    rerun_info = f" (pending: {pending} / total: {total})"
        except json.JSONDecodeError as exc:
            sys.stderr.write(f"Warning: could not parse rerun JSON output: {exc}\n")

    if mode.strip().lower() == "async":
        if os.environ.get("GITHUB_STEP_SUMMARY", "").strip():
            chronology = _format_chronology_markdown(
                target_run_id, _fetch_run_jobs(target_run_id)
            )
            summary = (
                f"> [!NOTE]\n"
                f"> **Hexaqueue Failed-Only Rerun** (`async`): Re-enqueued failed jobs in `{target_run_id}`{rerun_info}; final status deferred to async callback."
            )
            if chronology:
                summary = f"{summary}\n\n{chronology}"
            _append_step_summary(summary)
        return 0

    deadline = time.monotonic() + max(1.0, timeout_seconds)
    while time.monotonic() < deadline:
        status_res = subprocess.run(
            _hq_cmd("run", "status", target_run_id, "--format", "json"),
            capture_output=True,
            text=True,
            check=False,
        )
        if status_res.returncode == 0 and status_res.stdout.strip():
            try:
                data = json.loads(status_res.stdout)
                state = str(data.get("state", "")).upper()
                outcome = str(data.get("outcome", "")).upper()
                if state in ("DONE", "BLOCKED"):
                    sys.stdout.write(
                        f"Rerun '{target_run_id}' finished with state={state}, outcome={outcome}.\n"
                    )
                    succeeded = outcome in ("SUCCEEDED", "COMPLETED")
                    if os.environ.get("GITHUB_STEP_SUMMARY", "").strip():
                        callout = "NOTE" if succeeded else "CAUTION"
                        chronology = _format_chronology_markdown(
                            target_run_id, _fetch_run_jobs(target_run_id)
                        )
                        summary = (
                            f"> [!{callout}]\n"
                            f"> **Hexaqueue Failed-Only Rerun** (`sync`): `{target_run_id}`{rerun_info} finished with `{state}` / `{outcome}`."
                        )
                        if chronology:
                            summary = f"{summary}\n\n{chronology}"
                        _append_step_summary(summary)
                    return 0 if succeeded else 1
            except json.JSONDecodeError as exc:
                sys.stderr.write(f"Warning: could not parse run status JSON: {exc}\n")
        time.sleep(max(0.1, poll_interval_seconds))

    sys.stderr.write(f"Timed out waiting for rerun '{target_run_id}' to complete.\n")
    _append_step_summary(
        f"> [!CAUTION]\n> **Hexaqueue Failed-Only Rerun** (`sync`): Timed out waiting for `{target_run_id}`."
    )
    return 1


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``rerun_failed_jobs.py``."""
    parser = argparse.ArgumentParser(
        description="Rerun failed jobs in an existing Hexaqueue run"
    )
    parser.add_argument("--run-id", required=True, help="Originating Hexaqueue run ID")
    parser.add_argument(
        "--mode", default="sync", choices=["sync", "async"], help="CI execution mode"
    )
    parser.add_argument("--probe-attempt", default=None, help="cluster-probe attempt")
    parser.add_argument(
        "--run-attempt", type=int, default=None, help="github.run_attempt"
    )
    parser.add_argument("--poll-interval", type=float, default=10.0)
    parser.add_argument("--timeout", type=float, default=3300.0)
    args = parser.parse_args(argv)
    return rerun_failed_jobs(
        args.run_id,
        mode=args.mode,
        probe_attempt=args.probe_attempt,
        run_attempt=args.run_attempt,
        poll_interval_seconds=args.poll_interval,
        timeout_seconds=args.timeout,
    )


if __name__ == "__main__":
    raise SystemExit(main())
