"""Compute worker daemon agent for pull-based distributed test slice execution.

Notes/Architectural Intent:
    Implements the autonomous worker daemon running inside burst worker VMs/containers
    per ADR-008. The agent registers with the central coordinator, continuously maintains
    heartbeats to renew active leases, pulls test slices via long-polling, downloads CAS
    collateral via Pre-Authenticated Requests (PARs), executes pytest slices in isolation,
    uploads coverage artifacts directly to cloud object storage, and self-terminates
    upon sustained queue inactivity to guarantee scale-to-zero economics.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shlex
import shutil
import signal
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

_WORKER_INTERNAL_ENV_KEYS: tuple[str, ...] = (
    "HEXAQUEUE_CONTROLLER_URL",
    "HEXAQUEUE_URL",
    "HEXAQUEUE_JOIN_TOKEN",
    "HEXAQUEUE_ADMIN_TOKEN",
    "HEXAQUEUE_WORKER_ID",
    "HEXAQUEUE_WORKER_HOSTNAME",
    "HEXAQUEUE_WORKER_IP",
    "HEXAQUEUE_WORKER_PROVIDER",
    "HEXAQUEUE_WORKER_OCPUS",
    "HEXAQUEUE_WORKER_MEMORY_MB",
    "HEXAQUEUE_AGENT_IDLE_TIMEOUT",
    "HEXAQUEUE_AGENT_SCRATCH_DIR",
    "VIRTUAL_ENV",
    "UV_RUN_RECURSION_DEPTH",
    "UV_PROJECT_ENVIRONMENT",
    "UV_PYTHON",
    "PYTHONHOME",
)
_SHELL_METACHARACTERS: tuple[str, ...] = (
    "&&",
    "||",
    "|",
    ";",
    ">",
    "<",
    "$",
    "`",
    "\n",
)


def _find_uv_binary() -> str | None:
    """Locate the ``uv`` CLI executable across PATH and standard install directories.

    Returns:
        Absolute executable path to ``uv`` when available, else ``None``.

    Notes/Architectural Intent:
        Worker daemons started under minimal ``systemd`` environments inherit a
        restricted ``PATH`` that omits user-local install directories such as
        ``~/.local/bin`` or ``~/.cargo/bin``. Checking standard candidate paths
        ensures ``uv run --project`` reliably syncs workspace dependencies rather
        than falling back to the daemon's own virtual environment.
    """
    if path_uv := shutil.which("uv"):
        return path_uv

    home = Path.home()
    candidates = (
        home / ".local" / "bin" / "uv",
        home / ".cargo" / "bin" / "uv",
        Path("/usr/local/bin/uv"),
        Path("/root/.local/bin/uv"),
    )
    for candidate in candidates:
        with contextlib.suppress(OSError):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def _is_path_in_venv(entry: str, venv_root: Path) -> bool:
    """Return True when a PATH entry resolves inside ``venv_root``.

    Args:
        entry: Candidate ``PATH`` directory entry.
        venv_root: Resolved worker virtualenv root directory.

    Returns:
        ``True`` if ``entry`` resolves inside ``venv_root``, otherwise ``False``.

    Notes/Architectural Intent:
        Uses ``contextlib.suppress(OSError)`` so broken symlinks or unresolvable
        ``PATH`` segments safely return ``False`` instead of raising or leaving
        an empty ``except`` block.
    """
    with contextlib.suppress(OSError):
        return Path(entry).resolve().is_relative_to(venv_root)
    return False


def _sanitize_task_path(
    raw_path: str,
    worker_venv: str | None,
    uv_bin: str | None,
) -> str:
    """Strip the worker daemon virtualenv from ``PATH`` and expose ``uv``.

    Args:
        raw_path: Original ``PATH`` string inherited from the worker process.
        worker_venv: Active worker ``VIRTUAL_ENV`` path, if any.
        uv_bin: Resolved ``uv`` binary path, if found.

    Returns:
        Sanitized ``PATH`` string safe for isolated workspace task execution.

    Notes/Architectural Intent:
        Removes entries inside the worker agent's own virtualenv so child
        ``pytest`` or ``uv`` processes resolve executables from the target
        workspace instead of the daemon's environment, while appending the
        parent directory of ``uv_bin`` when missing.
    """
    venv_root: Path | None = None
    if worker_venv:
        with contextlib.suppress(OSError):
            venv_root = Path(worker_venv).resolve()

    filtered: list[str] = []
    for entry in raw_path.split(os.pathsep):
        if not entry:
            continue
        if venv_root is not None and _is_path_in_venv(entry, venv_root):
            continue
        filtered.append(entry)

    if uv_bin:
        uv_dir = str(Path(uv_bin).parent)
        if uv_dir not in filtered:
            filtered.append(uv_dir)

    return os.pathsep.join(filtered)


def _build_task_env(
    workspace: Path,
    task_env: dict[str, str] | None = None,
    *,
    ocpus: int | None = None,
) -> dict[str, str]:
    """Build sanitized subprocess environment for leased worker tasks.

    Args:
        workspace: Base workspace directory for the leased task.
        task_env: Optional explicit task environment overrides. When provided,
            ``PYTHONUNBUFFERED`` is enabled and explicit keys take precedence.
        ocpus: Optional advertised CPU core cap propagated to subprocess worker/thread
            variables (``PYTEST_XDIST_AUTO_NUM_WORKERS``, OpenMP/BLAS/Rayon) when set.

    Returns:
        Isolated environment dictionary safe to pass to child task processes.

    Notes/Architectural Intent:
        Strips worker daemon control-plane variables (such as
        ``HEXAQUEUE_CONTROLLER_URL`` and ``HEXAQUEUE_JOIN_TOKEN``) and virtual
        environment variables inherited from the agent's systemd service so
        hermetic unit tests and unprivileged tasks cannot unintentionally target
        the live cluster coordinator or resolve the daemon virtualenv.
    """
    env = os.environ.copy()
    worker_venv = env.get("VIRTUAL_ENV")
    for key in _WORKER_INTERNAL_ENV_KEYS:
        env.pop(key, None)

    env["PATH"] = _sanitize_task_path(
        env.get("PATH", ""),
        worker_venv,
        _find_uv_binary(),
    )

    src_paths: list[str] = [
        str(p) for p in sorted((workspace / "packages").glob("*/src"))
    ]
    if (workspace / "src").is_dir():
        src_paths.append(str(workspace / "src"))
    src_paths.append(str(workspace.resolve()))
    env["PYTHONPATH"] = os.pathsep.join(src_paths)

    if ocpus is not None and ocpus >= 1:
        cap = str(ocpus)
        for key in (
            "PYTEST_XDIST_AUTO_NUM_WORKERS",
            "OMP_NUM_THREADS",
            "OPENBLAS_NUM_THREADS",
            "MKL_NUM_THREADS",
            "NUMEXPR_NUM_THREADS",
            "RAYON_NUM_THREADS",
        ):
            env[key] = cap

    if task_env is not None:
        env["PYTHONUNBUFFERED"] = "1"
        env.update(task_env)
        env.pop("HEXAQUEUE_CWD", None)
    return env


def _uv_project_cmd_prefix(workspace: Path) -> list[str] | None:
    """Return ``uv run --project ...`` prefix syncing all workspace packages if present.

    Args:
        workspace: Base workspace directory inspected for ``pyproject.toml`` or ``uv.lock``.

    Returns:
        Command prefix list when ``uv`` and a project manifest exist, else ``None``.

    Notes/Architectural Intent:
        Multi-package uv workspaces (e.g. Hexastack) declare package dependencies in
        member ``pyproject.toml`` manifests under ``packages/*``. Passing
        ``--all-packages --all-extras --all-groups`` ensures remote worker slices
        provision member dependencies on first execution while staying a clean no-op
        for single-package repositories.
    """
    uv_bin = _find_uv_binary()
    has_uv_project = (workspace / "pyproject.toml").is_file() or (
        workspace / "uv.lock"
    ).is_file()
    if uv_bin and has_uv_project:
        return [
            uv_bin,
            "run",
            "--project",
            str(workspace),
            "--all-packages",
            "--all-extras",
            "--all-groups",
        ]
    return None


def _resolve_command_invocation(
    command: str,
    args: list[str],
    workspace: Path,
) -> tuple[bool, list[str] | str]:
    """Resolve how a batch command task should be invoked in a workspace.

    Args:
        command: Executable or single-string command line specified by the job.
        args: Explicit argument list (empty when job encoded args inside ``command``).
        workspace: Base workspace directory for ``uv run --project`` detection.

    Returns:
        Tuple of ``(use_shell, command_spec)`` where ``use_shell=True`` returns
        a shell command string and ``use_shell=False`` returns an ``argv`` list.

    Notes/Architectural Intent:
        Mirrors ``LocalSubprocessExecutionRuntimeAdapter`` semantics for jobs
        submitted with single-string commands (e.g. ``"echo 'Hello World'"`` or
        shell pipelines) while keeping explicit ``command`` + ``args`` tuples
        direct via ``create_subprocess_exec``.
    """
    if not args and any(tok in command for tok in _SHELL_METACHARACTERS):
        return True, command

    if not args and any(ch.isspace() for ch in command):
        try:
            tokens = shlex.split(command)
        except ValueError:
            return True, command
        if tokens:
            executable, resolved_args = tokens[0], tokens[1:]
        else:
            executable, resolved_args = command, []
    else:
        executable, resolved_args = command, list(args)

    uv_prefix = _uv_project_cmd_prefix(workspace)
    if (
        uv_prefix is not None
        and not Path(executable).is_absolute()
        and not executable.startswith("uv")
    ):
        return False, [*uv_prefix, executable, *resolved_args]
    return False, [executable, *resolved_args]


async def _terminate_process_group(
    proc: asyncio.subprocess.Process,
    grace_seconds: float = 5.0,
) -> None:
    """Terminate an active worker subprocess and its entire process group cleanly.

    Args:
        proc: Subprocess handle spawned by the worker agent.
        grace_seconds: Grace period in seconds between SIGTERM and SIGKILL.

    Notes/Architectural Intent:
        Terminates detached POSIX process groups (``start_new_session=True``) so
        hung child ``pytest`` or ``pytest-xdist`` workers cannot survive lease
        cancellation or slice wall-clock timeouts as orphaned background processes.
    """
    if getattr(proc, "returncode", None) is not None:
        return
    pid = getattr(proc, "pid", None)
    use_pg = (
        os.name != "nt"
        and isinstance(pid, int)
        and pid > 0
        and hasattr(os, "killpg")
        and hasattr(os, "getpgid")
    )
    with contextlib.suppress(ProcessLookupError, OSError):
        if use_pg and pid is not None:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        else:
            proc.terminate()
    with contextlib.suppress(TimeoutError, ProcessLookupError, OSError):
        await asyncio.wait_for(proc.wait(), timeout=max(0.05, grace_seconds))
    if getattr(proc, "returncode", None) is not None:
        return
    with contextlib.suppress(ProcessLookupError, OSError):
        if use_pg and pid is not None:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        else:
            proc.kill()
    with contextlib.suppress(TimeoutError, ProcessLookupError, OSError):
        await asyncio.wait_for(proc.wait(), timeout=2.0)


@dataclass
class WorkerAgentConfig:
    """Configuration settings for the compute worker daemon agent.

    Args:
        controller_url: Base URL of the central controller's internal worker interface.
        join_token: Shared cluster authentication token (X-Hexaqueue-Join-Token).
        worker_id: Unique identifier for this worker instance.
        hostname: Optional hostname identifier.
        ip_address: Optional private IP address inside cluster VCN.
        ocpus: Allocated hardware OCPUs / vCPUs.
        memory_mb: Allocated RAM in megabytes.
        heartbeat_interval_seconds: Cadence for active lease heartbeat renewal.
        poll_timeout_seconds: Long-poll duration when requesting pending slices.
        idle_timeout_seconds: Inactivity period before worker initiates scale-to-zero shutdown.
        slice_timeout_seconds: Maximum wall-clock runtime per leased slice in seconds
            (``<= 0`` disables local enforcement).
        scratch_dir: Base directory for unpacking session collateral and workspaces.
    """

    controller_url: str = "http://localhost:8001"
    join_token: str | None = None
    auth_token: str | None = None
    worker_id: str = field(default_factory=lambda: f"worker-{uuid4().hex[:8]}")
    hostname: str | None = None
    ip_address: str | None = None
    ocpus: int = 1
    memory_mb: int = 6144
    labels: dict[str, str] = field(default_factory=dict)
    max_jobs: int = 1
    max_cpu_pct: float | None = None
    max_memory_mb: int | None = None
    idle_only: bool = False
    ac_only: bool = False
    min_battery_pct: float | None = None
    critical_battery_pct: float = 15.0
    trust_tier: str = "SHARED"
    owner_id: str | None = None
    team_id: str | None = None
    requested_admin: bool = False
    lease_ttl_seconds: float | None = None
    heartbeat_interval_seconds: float = 15.0
    poll_timeout_seconds: float = 10.0
    idle_timeout_seconds: float = 180.0
    slice_timeout_seconds: float = 2400.0
    scratch_dir: Path | None = None

    def __post_init__(self) -> None:
        """Apply shorter default lease/heartbeat cadences for laptop pool workers."""
        if self.labels.get("pool") == "laptop":
            if self.lease_ttl_seconds is None:
                self.lease_ttl_seconds = 45.0
            if self.heartbeat_interval_seconds > 10.0:
                self.heartbeat_interval_seconds = 10.0

    @classmethod
    def from_env(cls) -> WorkerAgentConfig:
        """Construct configuration from environment variables.

        Returns:
            WorkerAgentConfig initialized from process environment.
        """
        controller_url = os.environ.get(
            "HEXAQUEUE_CONTROLLER_URL", "http://localhost:8001"
        ).rstrip("/")
        join_token = os.environ.get("HEXAQUEUE_JOIN_TOKEN")
        worker_id = os.environ.get("HEXAQUEUE_WORKER_ID") or f"worker-{uuid4().hex[:8]}"
        hostname = os.environ.get("HEXAQUEUE_WORKER_HOSTNAME")
        ip_address = os.environ.get("HEXAQUEUE_WORKER_IP") or os.environ.get(
            "HEXAQUEUE_IP_ADDRESS"
        )

        raw_ocpus = os.environ.get("HEXAQUEUE_WORKER_OCPUS")
        ocpus = (
            int(raw_ocpus)
            if raw_ocpus and raw_ocpus.isdigit()
            else (os.cpu_count() or 1)
        )

        raw_mem = os.environ.get("HEXAQUEUE_WORKER_MEMORY_MB")
        memory_mb = int(raw_mem) if raw_mem and raw_mem.isdigit() else 6144

        raw_idle = os.environ.get("HEXAQUEUE_AGENT_IDLE_TIMEOUT")
        idle_timeout = float(raw_idle) if raw_idle else 180.0

        raw_slice_timeout = os.environ.get("HEXAQUEUE_SLICE_TIMEOUT_SECONDS")
        slice_timeout = 2400.0
        if raw_slice_timeout:
            with contextlib.suppress(ValueError):
                slice_timeout = float(raw_slice_timeout)

        raw_scratch = os.environ.get("HEXAQUEUE_AGENT_SCRATCH_DIR")
        scratch_dir = Path(raw_scratch) if raw_scratch else None

        labels: dict[str, str] = {}
        raw_provider = (
            (os.environ.get("HEXAQUEUE_WORKER_PROVIDER") or "").strip().lower()
        )
        if raw_provider:
            labels["provider"] = raw_provider
        raw_region = (
            (
                os.environ.get("HEXAQUEUE_WORKER_REGION")
                or os.environ.get("OCI_REGION")
                or os.environ.get("AWS_REGION")
                or os.environ.get("GOOGLE_CLOUD_REGION")
                or ""
            )
            .strip()
            .lower()
        )
        if raw_region:
            labels["region"] = raw_region

        return cls(
            controller_url=controller_url,
            join_token=join_token,
            worker_id=worker_id,
            hostname=hostname,
            ip_address=ip_address,
            ocpus=max(1, ocpus),
            memory_mb=max(512, memory_mb),
            idle_timeout_seconds=idle_timeout,
            slice_timeout_seconds=slice_timeout,
            scratch_dir=scratch_dir,
            labels=labels,
        )
