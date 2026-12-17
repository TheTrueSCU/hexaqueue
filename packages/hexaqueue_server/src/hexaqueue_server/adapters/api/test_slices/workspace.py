"""Session workspace staging, collateral unpacking, and slice command helpers."""

import asyncio
import os
import re
import shutil
import sys
import tarfile
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from hexaqueue_core.domain.lease import (
    TestOutcomeRecord,
    TestSliceDispatch,
)

_UV_SYNC_LOCK = asyncio.Lock()
_RUNS_ROOT = Path("/tmp/hexaqueue/runs").resolve()  # noqa: S108
_SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")


def _resolve_session_workspace_dir(session_id: str) -> Path:
    """Validate ``session_id`` and resolve an isolated path under ``_RUNS_ROOT``."""
    if (
        not session_id
        or session_id in (".", "..")
        or not _SESSION_ID_PATTERN.fullmatch(session_id)
    ):
        msg = f"Invalid session_id: {session_id!r}"
        raise ValueError(msg)
    base_str = os.path.realpath(str(_RUNS_ROOT))
    candidate_str = os.path.realpath(os.path.normpath(str(Path(base_str) / session_id)))
    if not candidate_str.startswith(base_str + os.sep):
        msg = f"Session workspace path escapes runs root: {session_id!r}"
        raise ValueError(msg)
    return Path(candidate_str)


def _ensure_within_runs_root(path: Path) -> Path:
    """Ensure ``path`` resolves strictly inside ``_RUNS_ROOT`` before filesystem mutation."""
    base_str = os.path.realpath(str(_RUNS_ROOT))
    resolved_str = os.path.realpath(os.path.normpath(str(path)))
    if not resolved_str.startswith(base_str + os.sep):
        msg = f"Workspace path escapes runs root: {path!r}"
        raise ValueError(msg)
    return Path(resolved_str)


def _find_uv_binary() -> str | None:
    """Locate the uv executable on PATH or standard user installation directories."""
    found = shutil.which("uv")
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / "uv",
        Path.home() / ".cargo" / "bin" / "uv",
        Path("/usr/local/bin/uv"),
    ):
        if candidate.is_file():
            return str(candidate)
    return None


async def _sync_workspace_environment(workspace_dir: Path) -> None:
    """Synchronize a uv-managed workspace environment once prior to slice execution."""
    safe_dir = _ensure_within_runs_root(workspace_dir)
    if (
        not (safe_dir / "pyproject.toml").exists()
        or not (safe_dir / "uv.lock").exists()
    ):
        return
    uv_bin = _find_uv_binary()
    if not uv_bin:
        return
    sync_env = dict(os.environ)
    sync_env.pop("VIRTUAL_ENV", None)
    sync_env.pop("PYTHONPATH", None)
    async with _UV_SYNC_LOCK:
        try:
            proc = await asyncio.create_subprocess_exec(
                uv_bin,
                "sync",
                "--all-packages",
                "--all-extras",
                "--all-groups",
                cwd=str(workspace_dir),
                env=sync_env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
        except Exception:
            pass


def _build_slice_cmd(
    slice_spec: TestSliceDispatch,
    worker_index: int,
    is_container: bool,
    container_image: str | None,
    coverage_sources: list[str] | None = None,
    workspace_dir: Path | None = None,
) -> tuple[list[str], str, str]:
    """Construct execution command line, provider name, and worker ID for a slice."""
    cov_flags: list[str] = []
    if coverage_sources:
        for src in coverage_sources:
            cov_flags.append(f"--cov={src}")
        cov_flags.extend(["--cov-report=", "--cov-fail-under=0"])

    if is_container:
        container_bin = shutil.which("docker") or shutil.which("podman") or "docker"
        image = container_image or "hexaqueue-worker:latest"
        provider = "CONTAINER"
        worker_id = f"worker-container-{worker_index}"
        unique_suffix = uuid.uuid4().hex[:8]
        host_dir = workspace_dir or Path.cwd()
        cmd = [
            container_bin,
            "run",
            "--rm",
            "--name",
            f"hq-slice-{slice_spec.slice_id}-{unique_suffix}",
            "-v",
            f"{host_dir}:/workspace",
            "-w",
            "/workspace",
            image,
            "pytest",
            *slice_spec.test_nodeids,
            "-o",
            "addopts=",
            "-o",
            "consider_namespace_packages=true",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:hexaqueue",
            "--tb=short",
            "-q",
            *cov_flags,
        ]
        return cmd, provider, worker_id

    provider = os.getenv("HEXAQUEUE_CSP_PROVIDER", "LOCAL")
    worker_id = f"worker-{provider.lower()}-{worker_index}"

    pytest_bin = sys.executable
    pytest_args = ["-m", "pytest"]
    if workspace_dir:
        venv_python = workspace_dir / ".venv" / "bin" / "python"
        if venv_python.is_file():
            pytest_bin = str(venv_python)
        elif (workspace_dir / "pyproject.toml").exists():
            uv_path = _find_uv_binary()
            if uv_path:
                pytest_bin = uv_path
                pytest_args = ["run", "--directory", str(workspace_dir), "pytest"]

    cmd = [
        pytest_bin,
        *pytest_args,
        *slice_spec.test_nodeids,
        "-o",
        "addopts=",
        "-o",
        "consider_namespace_packages=true",
        "-p",
        "no:cacheprovider",
        "-p",
        "no:hexaqueue",
        "--tb=short",
        "-q",
        *cov_flags,
    ]
    return cmd, provider, worker_id


def _create_outcome_records(
    test_nodeids: list[str],
    outcome: str,
    duration: float,
    stdout: str | None = None,
    stderr: str | None = None,
    longrepr: str | None = None,
) -> list[TestOutcomeRecord]:
    """Create per-test outcome records partitioned across a slice."""
    per_item_duration = duration / max(1, len(test_nodeids))
    return [
        TestOutcomeRecord(
            nodeid=nid,
            outcome=outcome,
            duration_seconds=round(per_item_duration, 3),
            stdout=stdout,
            stderr=stderr,
            longrepr=longrepr,
        )
        for nid in test_nodeids
    ]


async def _fetch_git_target(
    root: Path, git_commit: str | None, git_ref: str | None
) -> None:
    """Fetch remote git commit or ref into local repository cache if needed."""
    if not git_ref and not git_commit:
        return
    ref_spec = f"{git_ref}:ci-target" if git_ref else git_commit
    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            "fetch",
            "origin",
            str(ref_spec),
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await proc.communicate()
    except Exception:
        pass


async def _resolve_bundle_path(
    collateral_id: str,
    collateral_service: Any,
) -> str | None:
    """Resolve local path or remote download PAR URL for a collateral bundle.

    Args:
        collateral_id: CAS bundle identifier.
        collateral_service: CollateralServicePort instance.

    Returns:
        Local path or remote HTTPS URL string, or None if unresolved.
    """
    bundle = await collateral_service.get_bundle(collateral_id)
    bundle_path_str = bundle.active_uri or bundle.staging_uri

    if not bundle_path_str or (
        not bundle_path_str.startswith("http")
        and not Path(bundle_path_str.removeprefix("file://")).exists()
    ):
        get_url_fn = getattr(collateral_service, "get_download_url", None)
        if callable(get_url_fn):
            dl_url = await get_url_fn(collateral_id)
            if dl_url and dl_url.startswith("http"):
                return str(dl_url)
    return bundle_path_str


async def _unpack_bundle_archive(bundle_path_str: str, target_dir: Path) -> bool:
    """Extract remote HTTP tarball or local archive into target directory.

    Args:
        bundle_path_str: Local file path or remote HTTP PAR URL.
        target_dir: Target directory path.

    Returns:
        True if successfully extracted, False otherwise.
    """
    if bundle_path_str.startswith(("http://", "https://")):

        def _fetch_and_unpack() -> None:
            with (
                urllib.request.urlopen(  # noqa: S310
                    bundle_path_str, timeout=60
                ) as resp,
                tarfile.open(fileobj=resp, mode="r|gz") as tar,
            ):
                tar.extractall(path=target_dir, filter="data")

        await asyncio.to_thread(_fetch_and_unpack)
        return True

    clean_path = Path(bundle_path_str.removeprefix("file://"))
    if clean_path.exists():
        with tarfile.open(clean_path, "r:gz") as tar:
            tar.extractall(path=target_dir, filter="data")
        return True
    return False


async def _extract_collateral_workspace(
    collateral_id: str,
    collateral_service: Any,
    target_dir: Path,
) -> bool:
    """Download or read collateral bundle archive and extract into target workspace directory.

    Args:
        collateral_id: CAS collateral bundle identifier.
        collateral_service: Injected collateral service port.
        target_dir: Destination workspace root directory.

    Returns:
        True if successfully unpacked, False otherwise.

    Notes/Architectural Intent:
        Supports both local filesystem paths and remote Pre-Authenticated Requests (PARs)
        over HTTPS (OCI Object Storage).
    """
    try:
        bundle_path_str = await _resolve_bundle_path(collateral_id, collateral_service)
        if not bundle_path_str:
            return False

        safe_target = _ensure_within_runs_root(target_dir)
        safe_target.parent.mkdir(parents=True, exist_ok=True)
        if safe_target.exists():
            shutil.rmtree(safe_target, ignore_errors=True)
        safe_target.mkdir(parents=True, exist_ok=True)

        unpacked = await _unpack_bundle_archive(bundle_path_str, safe_target)
        if unpacked:
            await _sync_workspace_environment(safe_target)
            return True
    except Exception:
        pass
    return False


async def _prepare_session_workspace(
    session_id: str,
    collateral_id: str | None = None,
    git_commit: str | None = None,
    git_ref: str | None = None,
    repo_root: Path | None = None,
    collateral_service: Any = None,
) -> Path | None:
    """Create an isolated, ephemeral workspace for session execution."""
    try:
        target_dir = _resolve_session_workspace_dir(session_id)
    except ValueError:
        return None

    # 1. Collateral-based workspace transport (client code under test)
    if collateral_id and collateral_service:
        success = await _extract_collateral_workspace(
            collateral_id, collateral_service, target_dir
        )
        if success:
            return target_dir

    # 2. Fallback to Git worktree (for server self-dogfooding)
    root = repo_root or Path.cwd()
    if not (root / ".git").exists():
        return None

    try:
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        if target_dir.exists():
            await _cleanup_session_workspace(target_dir, repo_root=root)

        await _fetch_git_target(root, git_commit, git_ref)

        target_ref = git_commit or ("ci-target" if git_ref else "HEAD")
        proc = await asyncio.create_subprocess_exec(
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "worktree",
            "add",
            "--detach",
            str(target_dir),
            target_ref,
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await proc.communicate()
        if proc.returncode == 0:
            return target_dir

        fallback_proc = await asyncio.create_subprocess_exec(
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "worktree",
            "add",
            "--detach",
            str(target_dir),
            "HEAD",
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await fallback_proc.communicate()
        if fallback_proc.returncode == 0:
            return target_dir
    except Exception:
        pass
    return None


async def _cleanup_session_workspace(
    workspace_dir: Path | None, repo_root: Path | None = None
) -> None:
    """Tear down and prune an ephemeral workspace."""
    if not workspace_dir:
        return
    try:
        safe_dir = _ensure_within_runs_root(workspace_dir)
    except ValueError:
        return
    if not safe_dir.exists():
        return
    root = repo_root or Path.cwd()
    if (root / ".git").exists():
        try:
            proc = await asyncio.create_subprocess_exec(
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "worktree",
                "remove",
                "--force",
                str(safe_dir),
                cwd=str(root),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
        except Exception:
            pass
    shutil.rmtree(safe_dir, ignore_errors=True)


def _configure_slice_env(
    workspace_dir: Path | None,
    cov_file: str,
    coverage_sources: list[str] | None,
) -> dict[str, str]:
    """Build isolated subprocess environment variables for a worker test slice."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("HEXAQUEUE_")}
    if workspace_dir:
        src_paths: list[str] = [
            str(p) for p in sorted((workspace_dir / "packages").glob("*/src"))
        ]
        if (workspace_dir / "src").is_dir():
            src_paths.append(str(workspace_dir / "src"))
        src_paths.append(str(workspace_dir))
        env["PYTHONPATH"] = os.pathsep.join(src_paths)
        if (workspace_dir / ".venv" / "bin").is_dir():
            venv_dir = workspace_dir / ".venv"
            env["VIRTUAL_ENV"] = str(venv_dir)
            env["PATH"] = f"{venv_dir / 'bin'}:{env.get('PATH', '')}"
    if coverage_sources:
        env["COVERAGE_FILE"] = cov_file
    return env
