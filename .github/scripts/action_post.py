"""GitHub Action post-hook cleanup for Setup Hexaqueue Cloud Mesh.

Notes/Architectural Intent:
    Invoked automatically by GitHub Actions ``post:`` (``post-if: always()``)
    via ``.github/action/post.js``. Cancels any remaining active run or test
    session ID files left behind on failure/cancellation/timeout and stops the
    background SSH tunnel. Always exits 0 so cleanup never masks real outcomes.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def _prepend_path(dir_path: Path) -> None:
    """Prepend ``dir_path`` to ``PATH`` when it exists."""
    if not dir_path.is_dir():
        return
    dir_str = str(dir_path)
    current = os.environ.get("PATH", "")
    parts = current.split(os.pathsep) if current else []
    if dir_str not in parts:
        os.environ["PATH"] = f"{dir_str}{os.pathsep}{current}" if current else dir_str


def main() -> int:
    """Run best-effort orphan cancellation and SSH tunnel teardown."""
    role = os.environ.get("STATE_ROLE", "setup").strip().lower()
    if role != "setup" or os.environ.get("STATE_LOCAL_ONLY") == "true":
        return 0

    _prepend_path(Path.home() / ".local" / "bin")
    _prepend_path(Path.cwd() / ".venv" / "bin")

    scripts_dir = Path(__file__).resolve().parent
    cancel_script = scripts_dir / "cancel_orphaned_workload.py"

    run_id_file = (
        os.environ.get("STATE_RUN_ID_FILE")
        or os.environ.get("HEXAQUEUE_RUN_ID_FILE")
        or ""
    ).strip()
    session_id_file = (
        os.environ.get("STATE_SESSION_ID_FILE")
        or os.environ.get("HEXAQUEUE_SESSION_ID_FILE")
        or ""
    ).strip()

    is_async_mode = os.environ.get("STATE_ACTION_MODE") == "async"

    if (
        not is_async_mode
        and run_id_file
        and Path(run_id_file).is_file()
        and cancel_script.is_file()
    ):
        subprocess.run(
            [
                sys.executable,
                str(cancel_script),
                "--kind",
                "run",
                "--id-file",
                run_id_file,
            ],
            check=False,
        )

    if (
        not is_async_mode
        and session_id_file
        and Path(session_id_file).is_file()
        and cancel_script.is_file()
    ):
        subprocess.run(
            [
                sys.executable,
                str(cancel_script),
                "--kind",
                "test-session",
                "--id-file",
                session_id_file,
            ],
            check=False,
        )

    if (
        os.environ.get("STATE_CLUSTER_READY") == "true"
        and os.environ.get("STATE_PROBE_ONLY") != "true"
        and shutil.which("hq")
    ):
        subprocess.run(["hq", "cluster", "tunnel", "--stop"], check=False)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
