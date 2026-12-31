"""Task execution, collateral unpacking, log streaming, and coverage upload mixin."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import logging
import os
import re
import shutil
import sys
import tarfile
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from hexaqueue_core.domain.lease import (
    SliceLease,
    SliceReportPayload,
    SliceTaskDescriptor,
)
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_worker.adapters.agent.env import (
    _build_task_env,
    _resolve_command_invocation,
    _terminate_process_group,
    _uv_project_cmd_prefix,
)

if TYPE_CHECKING:
    from hexaqueue_worker.adapters.agent.env import WorkerAgentConfig

_logger = logging.getLogger(__name__)
_PAR_TOKEN_RE = re.compile(r"(/p/)[^/]+(/)")


def _redact_presigned_url(url: str) -> str:
    """Mask presigned/PAR bearer tokens and query strings for safe logging.

    Args:
        url: Raw presigned or PAR URL string (OCI PAR, S3 SigV4, GCS, Azure SAS).

    Returns:
        Sanitized URL string safe for logs and failure reports.

    Notes/Architectural Intent:
        Cross-cloud workers receive short-lived presigned URLs whose OCI
        ``/p/<token>/`` path segment or signed query string grants bearer access
        to CAS objects; redacting prevents token leakage into job reports,
        databases, and operator dashboards.
    """
    redacted = _PAR_TOKEN_RE.sub(r"\1***REDACTED***\2", url)
    if "?" in redacted:
        redacted = redacted.split("?", 1)[0] + "?***REDACTED***"
    return redacted


class _WorkerExecutionMixin:
    """Mixin executing pytest slices and command tasks with log streaming."""

    if TYPE_CHECKING:
        config: WorkerAgentConfig
        _current_task_id: str | None
        _current_job_id: str | None
        _active_lease_cancelled: bool
        _active_procs: dict[str, asyncio.subprocess.Process]
        _cancelled_leases: set[str]

        def _headers(self) -> dict[str, str]:
            raise NotImplementedError

        def _collect_host_telemetry(self) -> dict[str, Any]:
            raise NotImplementedError

        async def heartbeat(self, client: httpx.AsyncClient) -> bool:
            raise NotImplementedError

    def _storage_locality_label(self, task: SliceTaskDescriptor) -> str:
        """Classify whether this worker executes in the same CSP as task storage."""
        worker_provider = (
            self.config.labels.get("provider")
            if isinstance(self.config.labels, dict)
            else None
        )
        same_csp = task.is_same_storage_csp(worker_provider)
        if same_csp is True:
            return "same-csp"
        if same_csp is False:
            return "cross-csp"
        return "unknown"

    async def _unpack_collateral(
        self, download_url: str, target_workspace: Path
    ) -> bool:
        """Download and unpack collateral workspace archive via PAR.

        Args:
            download_url: Pre-authenticated HTTP(S) GET URL.
            target_workspace: Target directory for unpacked code.

        Returns:
            True if extraction succeeded, False otherwise.
        """
        if not download_url.startswith(("http://", "https://")):
            _logger.warning(
                "Rejected non-HTTP(S) collateral URL scheme: %s",
                _redact_presigned_url(download_url),
            )
            return False

        target_workspace.mkdir(parents=True, exist_ok=True)
        safe_url = _redact_presigned_url(download_url)

        def _fetch() -> bool:
            try:
                with urllib.request.urlopen(  # noqa: S310
                    download_url, timeout=120
                ) as stream:
                    content = stream.read()
                with tarfile.open(fileobj=io.BytesIO(content), mode="r:*") as tar:
                    tar.extractall(path=target_workspace, filter="data")
                return True
            except Exception as exc:
                _logger.warning(
                    "Failed to fetch/unpack collateral from %s: %s",
                    safe_url,
                    exc,
                )
                return False

        return await asyncio.to_thread(_fetch)

    async def _upload_coverage(self, upload_url: str, coverage_path: Path) -> bool:
        """Upload .coverage file to object storage via Pre-Authenticated PUT URL.

        Args:
            upload_url: Pre-authenticated PUT URL.
            coverage_path: Local path to .coverage database file.

        Returns:
            True if upload succeeded, False otherwise.
        """
        if not upload_url.startswith(("http://", "https://")):
            return False
        if not coverage_path.exists():
            return False

        payload_bytes = coverage_path.read_bytes()
        safe_url = _redact_presigned_url(upload_url)

        def _put() -> bool:
            try:
                req = urllib.request.Request(  # noqa: S310
                    upload_url,
                    data=payload_bytes,
                    headers={"Content-Type": "application/octet-stream"},
                    method="PUT",
                )
                with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
                    status_code = int(resp.status)
                    if status_code not in (200, 201):
                        _logger.warning(
                            "Coverage upload to %s returned HTTP %d",
                            safe_url,
                            status_code,
                        )
                        return False
                    return True
            except Exception as exc:
                _logger.warning(
                    "Failed to upload coverage to %s: %s",
                    safe_url,
                    exc,
                )
                return False

        return await asyncio.to_thread(_put)

    async def _flush_log_chunks(
        self,
        client: httpx.AsyncClient | None,
        job_id: str | None,
        chunks: list[LogChunk],
    ) -> None:
        """Best-effort POST of incremental LogChunk batch to the central controller."""
        if client is None or not job_id or not chunks:
            return
        url = (
            f"{self.config.controller_url}/worker/{self.config.worker_id}/logs/{job_id}"
        )
        headers: dict[str, str] = {}
        if self.config.join_token:
            headers["X-Hexaqueue-Join-Token"] = self.config.join_token
        payload = [c.model_dump(mode="json") for c in chunks]
        with contextlib.suppress(Exception):
            await client.post(url, json=payload, headers=headers, timeout=5.0)

    async def _stream_process_output(
        self,
        proc: asyncio.subprocess.Process,
        job_id: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> tuple[int, str, str]:
        """Read subprocess stdout/stderr incrementally and flush live LogChunks."""
        stdout_parts: list[str] = []
        stderr_parts: list[str] = []
        pending: list[LogChunk] = []
        offset = 0
        last_flush = time.monotonic()
        flush_lock = asyncio.Lock()

        async def _flush_if_needed(force: bool = False) -> None:
            nonlocal last_flush
            async with flush_lock:
                now = time.monotonic()
                if pending and (force or len(pending) >= 20 or now - last_flush >= 1.0):
                    batch = list(pending)
                    pending.clear()
                    last_flush = now
                    await self._flush_log_chunks(client, job_id, batch)

        async def _pump(
            stream: asyncio.StreamReader | None,
            stream_name: str,
            sink: list[str],
        ) -> None:
            nonlocal offset
            if stream is None:
                return
            while True:
                line = await stream.readline()
                if not line or not isinstance(line, (bytes, bytearray)):
                    break
                text = line.decode(errors="replace")
                sink.append(text)
                if client is not None and job_id:
                    pending.append(
                        LogChunk(
                            job_id=job_id,
                            stream="stderr" if stream_name == "stderr" else "stdout",
                            content=text.rstrip("\n"),
                            offset=offset,
                            timestamp=datetime.now(UTC),
                        )
                    )
                    offset += 1
                    await _flush_if_needed(force=False)

        await asyncio.gather(
            _pump(proc.stdout, "stdout", stdout_parts),
            _pump(proc.stderr, "stderr", stderr_parts),
        )
        exit_code = await proc.wait()
        await _flush_if_needed(force=True)
        return exit_code or 0, "".join(stdout_parts), "".join(stderr_parts)

    async def _stream_with_lease_guard(
        self,
        proc: asyncio.subprocess.Process,
        *,
        lease_id: str | None = None,
        job_id: str | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> tuple[int, str, str]:
        """Run ``_stream_process_output`` with active lease tracking and wall-clock timeout."""
        if lease_id is not None:
            self._active_procs[lease_id] = proc
            if lease_id in self._cancelled_leases:
                await _terminate_process_group(proc)
        timeout_val = (
            self.config.slice_timeout_seconds
            if self.config.slice_timeout_seconds > 0.0
            else None
        )
        try:
            coro = self._stream_process_output(proc, job_id=job_id, client=client)
            if timeout_val is None:
                return await coro
            return await asyncio.wait_for(coro, timeout=timeout_val)
        except TimeoutError:
            await _terminate_process_group(proc)
            msg = f"Slice {job_id or lease_id or 'task'} exceeded worker timeout ({timeout_val:.1f}s)."
            return 124, "", msg
        finally:
            if lease_id is not None:
                self._active_procs.pop(lease_id, None)

    async def _run_pytest_slice(
        self,
        nodeids: list[str],
        coverage_sources: list[str] | None,
        workspace: Path,
        start_time: float,
        job_id: str | None = None,
        client: httpx.AsyncClient | None = None,
        lease_id: str | None = None,
    ) -> tuple[int, list[dict[str, Any]], str, str]:
        """Execute pytest command on specified test nodeids.

        Args:
            nodeids: Target test identifiers.
            coverage_sources: Optional coverage packages.
            workspace: Working directory path.
            start_time: Monotonic start timestamp.
            job_id: Optional job/slice identifier for live log streaming.
            client: Optional async HTTP client for streaming incremental log chunks.
            lease_id: Optional active lease identifier for cancellation tracking.

        Returns:
            Tuple of (exit_code, outcomes, stdout, stderr).
        """
        uv_prefix = _uv_project_cmd_prefix(workspace)
        if uv_prefix is not None:
            cmd = [
                *uv_prefix,
                "pytest",
                "-o",
                "junit_family=xunit2",
                "-p",
                "no:hexaqueue",
                "--cov-fail-under=0",
                "--cov-report=",
            ]
        else:
            cmd = [
                sys.executable,
                "-m",
                "pytest",
                "-o",
                "junit_family=xunit2",
                "-p",
                "no:hexaqueue",
                "--cov-fail-under=0",
                "--cov-report=",
            ]
        if coverage_sources:
            for src in coverage_sources:
                cmd.extend(["--cov", src])
        cmd.extend(nodeids)

        env = _build_task_env(workspace, ocpus=self.config.ocpus)

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(workspace),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=(os.name != "nt"),
        )
        exit_code, stdout_text, stderr_text = await self._stream_with_lease_guard(
            proc, lease_id=lease_id, job_id=job_id, client=client
        )

        item_outcome = "passed" if exit_code == 0 else "failed"
        duration_per_item = max(
            0.001,
            (time.monotonic() - start_time) / max(1, len(nodeids)),
        )
        outcomes = [
            {
                "nodeid": nid,
                "outcome": item_outcome,
                "duration_seconds": round(duration_per_item, 3),
                "stdout": stdout_text if exit_code != 0 else None,
                "stderr": stderr_text if exit_code != 0 else None,
            }
            for nid in nodeids
        ]
        return exit_code, outcomes, stdout_text, stderr_text

    async def _run_command_task(
        self,
        command: str,
        args: list[str],
        task_env: dict[str, str],
        workspace: Path,
        relative_cwd: str | None,
        start_time: float,
        job_id: str | None = None,
        client: httpx.AsyncClient | None = None,
        lease_id: str | None = None,
    ) -> tuple[int, list[dict[str, Any]], str, str]:
        """Execute arbitrary command or batch task in workspace.

        Args:
            command: Executable command string or entrypoint.
            args: Command-line arguments.
            task_env: Task-specific environment variables.
            workspace: Base workspace root directory.
            relative_cwd: Optional working directory relative to workspace root.
            start_time: Monotonic start timestamp.
            job_id: Optional job/slice identifier for live log streaming.
            client: Optional async HTTP client for streaming incremental log chunks.
            lease_id: Optional active lease identifier for cancellation tracking.

        Returns:
            Tuple of (exit_code, outcomes, stdout, stderr).
        """
        cwd_path = (workspace / relative_cwd).resolve() if relative_cwd else workspace
        if not cwd_path.exists():
            cwd_path = workspace

        use_shell, resolved_cmd = _resolve_command_invocation(command, args, workspace)
        env = _build_task_env(workspace, task_env, ocpus=self.config.ocpus)

        if use_shell and isinstance(resolved_cmd, str):
            proc = await asyncio.create_subprocess_shell(
                resolved_cmd,
                cwd=str(cwd_path),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=(os.name != "nt"),
            )
        else:
            cmd_list = (
                resolved_cmd if isinstance(resolved_cmd, list) else [str(resolved_cmd)]
            )
            proc = await asyncio.create_subprocess_exec(
                *cmd_list,
                cwd=str(cwd_path),
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=(os.name != "nt"),
            )
        exit_code, stdout_text, stderr_text = await self._stream_with_lease_guard(
            proc, lease_id=lease_id, job_id=job_id, client=client
        )

        item_outcome = "passed" if exit_code == 0 else "failed"
        duration = max(0.001, time.monotonic() - start_time)
        node_id = f"{command} {' '.join(args)}".strip()
        outcomes = [
            {
                "nodeid": node_id,
                "outcome": item_outcome,
                "duration_seconds": round(duration, 3),
                "stdout": stdout_text if exit_code != 0 else None,
                "stderr": stderr_text if exit_code != 0 else None,
            }
        ]
        return exit_code, outcomes, stdout_text, stderr_text

    async def _handle_coverage_upload(
        self,
        task: Any,
        workspace: Path,
    ) -> str | None:
        """Upload coverage artifact if present and presigned URL configured.

        Args:
            task: Slice task descriptor.
            workspace: Workspace root directory.

        Returns:
            Uploaded object storage key if successful, None otherwise.
        """
        if not task.coverage_upload_url:
            return None
        cov_path = workspace / ".coverage"
        if not cov_path.exists():
            return None
        uploaded = await self._upload_coverage(task.coverage_upload_url, cov_path)
        if uploaded:
            return f"coverage/{task.session_id}/{task.slice_id}.coverage"
        return None

    async def execute_slice(
        self,
        lease: SliceLease,
        client: httpx.AsyncClient | None = None,
    ) -> SliceReportPayload:
        """Execute leased test slice in isolated scratch workspace.

        Args:
            lease: Active SliceLease assigned to this worker.
            client: Optional HTTP client.

        Returns:
            SliceReportPayload containing execution outcomes, timing, and coverage details.
        """
        task = lease.task
        base_dir = self.config.scratch_dir or (
            Path("/tmp/hexaqueue-worker") / self.config.worker_id
        )
        workspace = base_dir / task.session_id
        workspace.mkdir(parents=True, exist_ok=True)

        start_time = time.monotonic()
        outcomes: list[dict[str, Any]] = []
        exit_code = 0
        stdout_text = ""
        stderr_text = ""
        error_msg: str | None = None
        cov_key: str | None = None
        inline_cov: dict[str, Any] | None = None

        try:
            if task.collateral_download_url:
                locality = self._storage_locality_label(task)
                _logger.info(
                    "Fetching collateral for slice %s (%s, storage=%s/%s): %s",
                    task.slice_id,
                    locality,
                    task.storage_provider or "unknown",
                    task.storage_region or "unknown",
                    _redact_presigned_url(task.collateral_download_url),
                )
                extracted = await self._unpack_collateral(
                    task.collateral_download_url, workspace
                )
                if not extracted:
                    error_msg = (
                        "Failed to download or extract collateral from "
                        f"{_redact_presigned_url(task.collateral_download_url)}"
                    )
                    exit_code = 1

            if exit_code == 0 and lease.lease_id not in self._cancelled_leases:
                if task.command:
                    (
                        exit_code,
                        outcomes,
                        stdout_text,
                        stderr_text,
                    ) = await self._run_command_task(
                        task.command,
                        task.args,
                        task.env,
                        workspace,
                        task.cwd,
                        start_time,
                        job_id=task.slice_id,
                        client=client,
                        lease_id=lease.lease_id,
                    )
                elif task.test_nodeids:
                    (
                        exit_code,
                        outcomes,
                        stdout_text,
                        stderr_text,
                    ) = await self._run_pytest_slice(
                        task.test_nodeids,
                        task.coverage_sources,
                        workspace,
                        start_time,
                        job_id=task.slice_id,
                        client=client,
                        lease_id=lease.lease_id,
                    )

            if lease.lease_id in self._cancelled_leases:
                exit_code = 130
                error_msg = f"Lease {lease.lease_id} cancelled by coordinator"

            cov_key = await self._handle_coverage_upload(task, workspace)
            cov_path = workspace / ".coverage"
            if cov_path.exists():
                cov_bytes = cov_path.read_bytes()
                inline_cov = {
                    "sqlite_b64": base64.b64encode(cov_bytes).decode("ascii"),
                    "workspace_root": str(workspace.resolve()),
                }

        except Exception as exc:
            exit_code = 1
            error_msg = str(exc)
        finally:
            self._cancelled_leases.discard(lease.lease_id)
            shutil.rmtree(workspace, ignore_errors=True)

        duration = max(0.001, round(time.monotonic() - start_time, 3))
        return SliceReportPayload(
            lease_id=lease.lease_id,
            slice_id=task.slice_id,
            worker_id=self.config.worker_id,
            coverage_data=inline_cov,
            coverage_object_key=cov_key,
            duration_seconds=duration,
            error_message=error_msg,
            exit_code=exit_code,
            outcomes=outcomes,
            stdout=stdout_text[:4000] if stdout_text else None,
            stderr=stderr_text[:4000] if stderr_text else None,
        )
