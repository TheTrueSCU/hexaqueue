"""GitHub Action main entrypoint for Setup Hexaqueue Cloud Mesh.

Notes/Architectural Intent:
    Invoked by the thin ``node20`` shim (``.github/action/main.js``) using only
    the Python standard library. Handles local-only bypass, CLI installation,
    ``$RUNNER_TEMP`` credential hydration with ``::add-mask::`` secret masking,
    cluster discovery/tunneling, and ``$GITHUB_STATE`` persistence for ``post:``.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

SENSITIVE_KEY_RE = re.compile(r"(?:_TOKEN|_KEY|_SECRET|_PASSWORD|_B64)$", re.IGNORECASE)
VALID_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _get_input(name: str, default: str = "") -> str:
    """Read a GitHub Action input from ``INPUT_<NAME>``."""
    raw = os.environ.get(f"INPUT_{name.upper()}")
    if raw is None:
        return default
    stripped = raw.strip()
    return stripped if stripped else default


def _append_github_file_var(file_env_var: str, name: str, value: str) -> None:
    """Append ``name=value`` to a GitHub Actions file command (EOF-safe)."""
    target = os.environ.get(file_env_var, "").strip()
    if not target:
        return
    path = Path(target)
    if "\n" in value or "\r" in value:
        delimiter = f"ghadelimiter_{uuid.uuid4().hex}"
        payload = f"{name}<<{delimiter}\n{value}\n{delimiter}\n"
    else:
        payload = f"{name}={value}\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(payload)


def _set_output(name: str, value: str) -> None:
    """Write an action output variable to ``GITHUB_OUTPUT``."""
    _append_github_file_var("GITHUB_OUTPUT", name, value)


def _set_env(name: str, value: str) -> None:
    """Export an environment variable to both current process and ``GITHUB_ENV``."""
    os.environ[name] = value
    _append_github_file_var("GITHUB_ENV", name, value)


def _save_state(name: str, value: str) -> None:
    """Persist state to ``GITHUB_STATE`` for the ``post:`` lifecycle hook."""
    _append_github_file_var("GITHUB_STATE", name, value)


def _add_path(dir_path: Path) -> None:
    """Prepend ``dir_path`` to ``PATH`` and ``GITHUB_PATH``."""
    dir_str = str(dir_path)
    current = os.environ.get("PATH", "")
    parts = current.split(os.pathsep) if current else []
    if dir_str not in parts:
        os.environ["PATH"] = f"{dir_str}{os.pathsep}{current}" if current else dir_str
    github_path = os.environ.get("GITHUB_PATH", "").strip()
    if github_path:
        with Path(github_path).open("a", encoding="utf-8") as handle:
            handle.write(f"{dir_str}\n")


def _log(message: str) -> None:
    """Write a line to stdout and flush immediately for GitHub Actions logs."""
    sys.stdout.write(f"{message}\n")
    sys.stdout.flush()


def _mask_secret(value: str) -> None:
    """Emit ``::add-mask::`` for each non-empty line of a secret value."""
    for line in value.splitlines():
        stripped = line.strip()
        if stripped:
            sys.stdout.write(f"::add-mask::{stripped}\n")
            sys.stdout.flush()


def _is_sensitive_key(key: str) -> bool:
    """Return True when ``key`` represents a secret that should be masked."""
    if not key or key == "HEXAQUEUE_SSH_KEY":
        return False
    return bool(SENSITIVE_KEY_RE.search(key))


def _load_event_payload() -> dict[str, object] | None:
    """Read and parse the GitHub Actions event JSON payload if present."""
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not event_path or not Path(event_path).is_file():
        return None
    try:
        loaded = json.loads(Path(event_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        _log(
            f"Ignoring unreadable GITHUB_EVENT_PATH ({exc}); falling back to action mode."
        )
        return None
    return loaded if isinstance(loaded, dict) else None


def _resolve_head_sha() -> str:
    """Resolve the PR branch head SHA when running on pull_request, else GITHUB_SHA."""
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        payload = _load_event_payload()
        pr = payload.get("pull_request") if payload is not None else None
        head = pr.get("head") if isinstance(pr, dict) else None
        pr_sha = head.get("sha") if isinstance(head, dict) else None
        if isinstance(pr_sha, str) and pr_sha.strip():
            return pr_sha.strip()
    return os.environ.get("GITHUB_SHA", "").strip()


def _resolve_mode(raw_mode: str, async_ci: bool) -> tuple[str, str]:
    """Resolve effective execution mode (``sync`` or ``async``) and its source."""
    normalized = raw_mode.lower().strip()
    if normalized not in ("auto", "sync", "async"):
        msg = f"Unsupported action mode {raw_mode!r}; expected 'auto', 'sync', or 'async'."
        raise ValueError(msg)

    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        payload = _load_event_payload()
        if payload is not None:
            pr = payload.get("pull_request")
            raw_labels = pr.get("labels", []) if isinstance(pr, dict) else []
            labels = {
                str(item.get("name", ""))
                for item in raw_labels
                if isinstance(item, dict)
            }
            if "ci:sync" in labels:
                return "sync", "PR label `ci:sync`"
            if "ci:async" in labels:
                return "async", "PR label `ci:async`"

    if normalized in ("sync", "async"):
        return normalized, f"action input `mode={normalized}`"
    if async_ci or os.environ.get("HEXAQUEUE_ASYNC_CI", "").lower() == "true":
        return "async", "repository variable `HEXAQUEUE_ASYNC_CI=true`"
    return "sync", "default"


def _emit_outputs(cluster_ready: str, cluster_host: str, mode: str = "sync") -> None:
    """Emit both kebab-case and snake_case action outputs."""
    _set_output("attempt", os.environ.get("GITHUB_RUN_ATTEMPT", "1").strip() or "1")
    _set_output("cluster-ready", cluster_ready)
    _set_output("cluster_ready", cluster_ready)
    _set_output("cluster-host", cluster_host)
    _set_output("cluster_host", cluster_host)
    _set_output("mode", mode)
    _set_output("ci_mode", mode)


def _run_cancel_role() -> int:
    """Cancel any orphaned Hexaqueue run or test session ID files."""
    scripts_dir = Path(__file__).resolve().parent
    cancel_script = scripts_dir / "cancel_orphaned_workload.py"
    if not cancel_script.is_file():
        return 0
    for kind, env_var in (
        ("run", "HEXAQUEUE_RUN_ID_FILE"),
        ("test-session", "HEXAQUEUE_SESSION_ID_FILE"),
    ):
        id_file = os.environ.get(env_var, "").strip()
        if id_file and Path(id_file).is_file():
            subprocess.run(
                [
                    sys.executable,
                    str(cancel_script),
                    "--kind",
                    kind,
                    "--id-file",
                    id_file,
                ],
                check=False,
            )
    return 0


def _run_rerun_role() -> int:
    """Re-enqueue failed jobs in an existing Hexaqueue run when Re-run failed jobs is detected."""
    scripts_dir = Path(__file__).resolve().parent
    rerun_script = scripts_dir / "rerun_failed_jobs.py"
    if not rerun_script.is_file():
        _set_output("reran", "false")
        return 0

    probe_attempt = _get_input("probe-attempt")
    run_attempt_str = os.environ.get("GITHUB_RUN_ATTEMPT", "1").strip() or "1"
    try:
        run_attempt = int(run_attempt_str)
    except ValueError:
        run_attempt = 1

    if run_attempt <= 1 or (probe_attempt and probe_attempt == str(run_attempt)):
        _set_output("reran", "false")
        return 0

    hq_run_id = _get_input("hexaqueue-run-id")
    if not hq_run_id:
        gh_run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
        gh_repo = os.environ.get("GITHUB_REPOSITORY", "").strip().rsplit("/", 1)[-1]
        attempt_part = probe_attempt or str(max(1, run_attempt - 1))
        if gh_repo:
            hq_run_id = f"github-action-{gh_repo}-{gh_run_id}-attempt-{attempt_part}"
        else:
            hq_run_id = f"github-action-{gh_run_id}-attempt-{attempt_part}"

    mode = _get_input("mode", "sync").lower()
    if mode not in ("sync", "async"):
        mode = "sync"

    cmd = [
        sys.executable,
        str(rerun_script),
        "--run-id",
        hq_run_id,
        "--mode",
        mode,
        "--run-attempt",
        str(run_attempt),
    ]
    if probe_attempt:
        cmd.extend(["--probe-attempt", probe_attempt])
    res = subprocess.run(cmd, check=False)
    return res.returncode


def _run_finalize_role() -> int:
    """Verify upstream CI jobs, post Commit Status, and optionally update CI duration."""
    scripts_dir = Path(__file__).resolve().parent
    finalize_script = scripts_dir / "finalize_async.sh"
    gh_token = _get_input("github-token", os.environ.get("GITHUB_TOKEN", ""))
    gh_run_id = _get_input("gh-run-id")
    head_sha = _get_input("head-sha")
    hq_run_id = _get_input("hexaqueue-run-id")
    hq_status = _get_input("hexaqueue-status", "COMPLETED")
    hq_summary = _get_input("hexaqueue-summary")
    hq_details_url = _get_input("hexaqueue-details-url")
    hq_results_json = _get_input("hexaqueue-results-json")
    status_context = _get_input("status-context", "ci-success")
    verify_part1 = _get_input("verify-part1-jobs", "true")
    pr_number = _get_input("pr-number")
    poll_interval = _get_input("poll-interval-seconds", "15")
    poll_timeout = _get_input("poll-timeout-seconds", "300")

    env = {
        **os.environ,
        "GH_TOKEN": gh_token,
        "GITHUB_TOKEN": gh_token,
        "GH_RUN_ID": gh_run_id,
        "HEAD_SHA": head_sha,
        "HQ_RUN_ID": hq_run_id,
        "HQ_STATUS": hq_status,
        "HQ_SUMMARY": hq_summary,
        "HQ_DETAILS_URL": hq_details_url,
        "HQ_RESULTS_JSON": hq_results_json,
        "STATUS_CONTEXT": status_context,
        "VERIFY_PART1": verify_part1,
        "INPUT_PR": pr_number,
        "POLL_INTERVAL_SECONDS": poll_interval,
        "POLL_TIMEOUT_SECONDS": poll_timeout,
    }
    res = subprocess.run(["bash", str(finalize_script)], env=env, check=False)

    update_duration = _get_input("update-pr-duration", "true").lower() == "true"
    duration_workflow = _get_input("duration-workflow", "CI")
    duration_branch = _get_input("duration-branch", "main")
    if update_duration and hq_status != "CANCELLED" and shutil.which("uvx"):
        cmd = [
            "uvx",
            "--from",
            "hexaqual>=0.23.0",
            "hexaqual",
            "gh",
            "ci-duration",
            "--workflow",
            duration_workflow,
            "--branch",
            duration_branch,
            "--summary",
            "--async-status",
            hq_status,
        ]
        if hq_summary:
            cmd.extend(["--async-summary", hq_summary])
        if hq_results_json:
            cmd.extend(["--async-results-json", hq_results_json])
        if gh_run_id:
            cmd.extend(["--run-id", gh_run_id])
        if pr_number:
            cmd.extend(["--pr", pr_number])
        subprocess.run(cmd, env=env, check=False)

    return res.returncode


def _ensure_cli_installed(version_req: str) -> None:
    """Locate or install ``hexaqueue-cli`` (``hq``) safely without shell=True."""
    home_local_bin = Path.home() / ".local" / "bin"
    if home_local_bin.is_dir():
        _add_path(home_local_bin)

    if shutil.which("hq"):
        ver_res = subprocess.run(
            ["hq", "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        ver_text = ver_res.stdout.strip() if ver_res.returncode == 0 else "ready"
        _log(f"Hexaqueue CLI is already installed ({ver_text}).")
        return

    local_venv_bin = Path.cwd() / ".venv" / "bin"
    if (local_venv_bin / "hq").is_file():
        _log("Hexaqueue CLI found in local .venv/bin/hq")
        _add_path(local_venv_bin)
        return

    if (Path.cwd() / "packages" / "hexaqueue_cli" / "pyproject.toml").is_file():
        _log("Detected local workspace; syncing hexaqueue...")
        sync_res = subprocess.run(
            ["uv", "sync", "--package", "hexaqueue"],
            check=False,
        )
        if sync_res.returncode != 0:
            msg = f"uv sync --package hexaqueue failed with exit code {sync_res.returncode}"
            raise RuntimeError(msg)
        if local_venv_bin.is_dir():
            _add_path(local_venv_bin)
        return

    _log(f"Installing Hexaqueue CLI ({version_req})...")
    pkg_spec = f"hexaqueue{version_req}"
    install_attempts = [
        [
            "uv",
            "tool",
            "install",
            "--from",
            pkg_spec,
            "--with",
            "hypothesis",
            "--with",
            "greenlet",
            "hexaqueue-cli",
        ],
        ["pip", "install", "--user", pkg_spec, "hypothesis", "greenlet"],
        ["pip", "install", pkg_spec, "hypothesis", "greenlet"],
    ]
    for cmd in install_attempts:
        if not shutil.which(cmd[0]):
            continue
        res = subprocess.run(cmd, check=False)
        if res.returncode == 0:
            _add_path(home_local_bin)
            return

    msg = f"Failed to install Hexaqueue CLI ({pkg_spec})."
    raise RuntimeError(msg)


def _hydrate_cluster_env(payload: str, runner_temp: Path) -> Path | None:
    """Write ``cluster-env`` to ``$RUNNER_TEMP`` (0600), mask secrets, and export."""
    if not payload.strip():
        return None

    env_file = runner_temp / "hexaqueue-cluster.env"
    env_file.write_text(f"{payload}\n", encoding="utf-8")
    env_file.chmod(0o600)

    ssh_key_b64 = ""
    entries: list[tuple[str, str]] = []
    for raw_line in payload.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not VALID_ENV_KEY_RE.match(key):
            continue
        val = raw_val.replace("\r", "")
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        if key == "HEXAQUEUE_SSH_KEY_B64":
            ssh_key_b64 = re.sub(r'[\s"\']', "", val)
            continue
        entries.append((key, val))

    if ssh_key_b64:
        _mask_secret(ssh_key_b64)
        ssh_dir = Path.home() / ".ssh"
        ssh_dir.mkdir(parents=True, exist_ok=True)
        ssh_dir.chmod(0o700)
        key_path = ssh_dir / "hexaqueue_ci_id"
        key_path.write_bytes(base64.b64decode(ssh_key_b64))
        key_path.chmod(0o600)
        with env_file.open("a", encoding="utf-8") as handle:
            handle.write(f"HEXAQUEUE_SSH_KEY={key_path}\n")
        _set_env("HEXAQUEUE_SSH_KEY", str(key_path))

    for key, val in entries:
        if _is_sensitive_key(key):
            _mask_secret(val)
        _set_env(key, val)

    return env_file


def _parse_pr_number(github_ref: str) -> str:
    """Extract PR number from ``refs/pull/<num>/merge`` when present."""
    match = re.match(r"^refs/pull/(\d+)/", github_ref.strip())
    return match.group(1) if match else ""


def main() -> int:
    """Execute action setup, probe, finalize, or cancel role."""
    role = _get_input("role", "setup").lower()
    _save_state("ROLE", role)
    if role == "finalize":
        return _run_finalize_role()
    if role == "cancel":
        return _run_cancel_role()
    if role == "rerun":
        return _run_rerun_role()

    local_only = _get_input("local-only", "false") == "true"
    step_summary = _get_input("step-summary", "true") == "true"
    probe_only = role == "probe" or _get_input("probe-only", "false") == "true"
    auto_tunnel = _get_input("auto-tunnel", "true") == "true"
    version_req = _get_input("version", ">=0.12.0")
    raw_mode = _get_input("mode", "auto")
    async_ci = _get_input("async-ci", "false").lower() == "true"
    fail_fast = _get_input("fail-fast", "false").lower() == "true"
    mode, mode_source = _resolve_mode(raw_mode, async_ci)
    _log(f"Resolved CI execution mode: {mode} ({mode_source})")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if step_summary and summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as handle:
            handle.write(
                f"> [!NOTE]\n> **CI Execution Mode**: `{mode}` (resolved from {mode_source})\n\n"
            )
    cluster_env_payload = os.environ.get("INPUT_CLUSTER-ENV", "")

    runner_temp = Path(os.environ.get("RUNNER_TEMP") or tempfile.gettempdir())
    runner_temp.mkdir(parents=True, exist_ok=True)
    run_id_file = os.environ.get("HEXAQUEUE_RUN_ID_FILE") or str(
        runner_temp / "hexaqueue-active-run.id"
    )
    session_id_file = os.environ.get("HEXAQUEUE_SESSION_ID_FILE") or str(
        runner_temp / "hexaqueue-active-session.id"
    )

    _save_state("LOCAL_ONLY", "true" if local_only else "false")
    _save_state("PROBE_ONLY", "true" if probe_only else "false")
    _save_state("ACTION_MODE", mode)
    _save_state("RUN_ID_FILE", run_id_file)
    _save_state("SESSION_ID_FILE", session_id_file)

    if local_only:
        _emit_outputs("false", "", mode)
        _save_state("CLUSTER_READY", "false")
        _log("local-only=true: bypassing Hexaqueue cluster discovery and tunneling.")
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
        if step_summary and summary_path:
            with Path(summary_path).open("a", encoding="utf-8") as handle:
                handle.write(
                    "### ⚠️ Hexaqueue Cloud Bypassed (`local-only=true`)\n\n"
                    "Cluster discovery and tunneling skipped; runner will execute locally.\n"
                )
        return 0

    if not os.environ.get("HEXAQUEUE_RUN_ID_FILE"):
        _set_env("HEXAQUEUE_RUN_ID_FILE", run_id_file)
    if not os.environ.get("HEXAQUEUE_SESSION_ID_FILE"):
        _set_env("HEXAQUEUE_SESSION_ID_FILE", session_id_file)
    _set_env("HEXAQUEUE_ACTION_MODE", mode)
    if fail_fast:
        _set_env("HEXAQUEUE_FAIL_FAST", "true")
    # Propagate non-secret GitHub actor identity for ownership ("mine") scoping.
    # Raw GITHUB_TOKEN is never exported or forwarded to remote workers.
    gh_actor = os.environ.get("GITHUB_ACTOR", "").strip()
    gh_actor_id = os.environ.get("GITHUB_ACTOR_ID", "").strip()
    if gh_actor:
        _set_env("HEXAQUEUE_GH_ACTOR", gh_actor)
    if gh_actor_id:
        _set_env("HEXAQUEUE_GH_ACTOR_ID", gh_actor_id)
    if mode == "async":
        gh_repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
        gh_sha = _resolve_head_sha()
        gh_run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
        gh_pr = _parse_pr_number(os.environ.get("GITHUB_REF", ""))
        if gh_repo:
            _set_env("HEXAQUEUE_GH_REPOSITORY", gh_repo)
        if gh_sha:
            _set_env("HEXAQUEUE_GH_HEAD_SHA", gh_sha)
        if gh_run_id:
            _set_env("HEXAQUEUE_GH_RUN_ID", gh_run_id)
        if gh_pr:
            _set_env("HEXAQUEUE_GH_PR_NUMBER", gh_pr)

    _ensure_cli_installed(version_req)
    _hydrate_cluster_env(cluster_env_payload, runner_temp)

    scripts_dir = Path(__file__).resolve().parent
    probe_script = scripts_dir / "probe_cluster_readiness.py"
    summary_script = scripts_dir / "emit_cluster_summary.py"

    cmd_env = {**os.environ, "NO_COLOR": "1"}
    discover_res = subprocess.run(
        ["hq", "cluster", "discover", "--format", "json"],
        capture_output=True,
        text=True,
        env=cmd_env,
        check=False,
    )
    discovery = (
        discover_res.stdout.strip()
        if discover_res.returncode == 0 and discover_res.stdout.strip()
        else "[]"
    )
    _log(f"Discovered fleet topology: {discovery}")

    select_res = subprocess.run(
        [sys.executable, str(probe_script), "--select-host"],
        input=discovery,
        capture_output=True,
        text=True,
        env=cmd_env,
        check=False,
    )
    selected_host = select_res.stdout.strip() if select_res.returncode == 0 else ""

    cluster_ready = "false"
    cluster_host = ""

    if auto_tunnel and selected_host:
        _log(f"Establishing zero-trust SSH tunnel to {selected_host}...")
        tunnel_cmd = ["hq", "cluster", "tunnel", "--host", selected_host]
        ssh_key_path = Path.home() / ".ssh" / "hexaqueue_ci_id"
        if ssh_key_path.is_file():
            tunnel_cmd.extend(["--key", str(ssh_key_path)])

        tunnel_res = subprocess.run(tunnel_cmd, env=cmd_env, check=False)
        if tunnel_res.returncode == 0:
            _log(
                f"Tunnel successfully established to Hexaqueue controller ({selected_host})."
            )
            ready_res = subprocess.run(
                [sys.executable, str(probe_script), "--check-ready"],
                capture_output=True,
                text=True,
                env=cmd_env,
                check=False,
            )
            ready_ok = (
                ready_res.stdout.strip() if ready_res.returncode == 0 else "false"
            )
            if ready_ok == "true":
                cluster_ready = "true"
                cluster_host = selected_host
            else:
                reason_detail = ready_res.stderr.strip()
                suffix = f" ({reason_detail})" if reason_detail else ""
                _log(
                    f"Controller at {selected_host} is not ready on "
                    f"/health/ready{suffix}; falling back to local execution."
                )
                subprocess.run(
                    ["hq", "cluster", "tunnel", "--stop"], env=cmd_env, check=False
                )

            if probe_only and cluster_ready == "true":
                _log("Probe-only mode enabled: tearing down probe tunnel...")
                subprocess.run(
                    ["hq", "cluster", "tunnel", "--stop"], env=cmd_env, check=False
                )

    if cluster_ready != "true":
        _log("No reachable cloud cluster nodes available; setting cluster_ready=false.")

    _emit_outputs(cluster_ready, cluster_host, mode)
    _save_state("CLUSTER_READY", cluster_ready)

    if step_summary:
        subprocess.run(
            [sys.executable, str(summary_script)],
            env={
                **cmd_env,
                "DISCOVERY_JSON": discovery,
                "SELECTED_HOST": selected_host,
                "CLUSTER_READY": cluster_ready,
            },
            check=False,
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
