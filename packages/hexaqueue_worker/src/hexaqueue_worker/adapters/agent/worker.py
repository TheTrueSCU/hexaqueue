"""WorkerAgent daemon lifecycle, registration, heartbeat, and CLI entrypoint."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

import httpx

from hexaqueue_core.domain.lease import (
    SliceLease,
    SliceReportPayload,
    TrustTier,
    WorkerRegistration,
)
from hexaqueue_worker.adapters.agent.env import (
    WorkerAgentConfig,
    _terminate_process_group,
)
from hexaqueue_worker.adapters.agent.execution import _WorkerExecutionMixin


class WorkerAgent(_WorkerExecutionMixin):
    """Autonomous pull agent executing distributed test slices on compute nodes.

    Args:
        config: Optional WorkerAgentConfig configuration instance.
        client: Optional httpx.AsyncClient instance for testing or connection pooling.

    Notes/Architectural Intent:
        Communicates with the central SliceLeaseCoordinator via internal HTTP API (port 8001).
        Decoupled from controller implementation details; requires only standard HTTP REST
        and Object Storage Pre-Authenticated Requests (PARs).
    """

    def __init__(
        self,
        config: WorkerAgentConfig | None = None,
        client: httpx.AsyncClient | None = None,
        *,
        on_registered: Any = None,
    ) -> None:
        self.config = config or WorkerAgentConfig.from_env()
        self._custom_client = client
        self._on_registered = on_registered
        self._active_leases: set[str] = set()
        self._active_procs: dict[str, asyncio.subprocess.Process] = {}
        self._cancelled_leases: set[str] = set()
        self._stop_event = asyncio.Event()

    def _headers(self) -> dict[str, str]:
        """Construct HTTP headers with optional join or bearer auth token."""
        headers = {"content-type": "application/json"}
        if self.config.join_token:
            headers["x-hexaqueue-join-token"] = self.config.join_token
        if self.config.auth_token:
            headers["authorization"] = f"Bearer {self.config.auth_token}"
        return headers

    def _read_battery_status(self) -> tuple[float | None, bool | None]:
        """Read (battery_pct, on_ac_power) from Linux sysfs when available."""
        supply_dir = Path("/sys/class/power_supply")
        if not supply_dir.is_dir():
            return None, None
        battery_pct: float | None = None
        on_ac: bool | None = None
        for entry in supply_dir.iterdir():
            if not entry.is_dir():
                continue
            try:
                ptype = (entry / "type").read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if ptype == "Mains":
                with contextlib.suppress(OSError):
                    online = (entry / "online").read_text(encoding="utf-8").strip()
                    on_ac = online == "1"
            elif ptype == "Battery" and battery_pct is None:
                with contextlib.suppress(OSError, ValueError):
                    cap = (entry / "capacity").read_text(encoding="utf-8").strip()
                    battery_pct = float(cap)
        return battery_pct, on_ac

    def _sleep_inhibitor_command(self) -> list[str] | None:
        """Return platform-appropriate sleep inhibitor command while active."""
        import shutil
        import sys

        if sys.platform == "darwin" and shutil.which("caffeinate"):
            return ["caffeinate", "-i", "-s"]
        if sys.platform.startswith("linux") and shutil.which("systemd-inhibit"):
            return [
                "systemd-inhibit",
                "--what=sleep:idle",
                "--who=hexaqueue-worker",
                "--why=Executing active Hexaqueue slice lease",
                "sleep",
                "infinity",
            ]
        return None

    def should_drain_for_battery(self) -> bool:
        """Return True when discharging below the critical battery floor."""
        battery_pct, on_ac = self._read_battery_status()
        if battery_pct is None or on_ac is True:
            return False
        return battery_pct < self.config.critical_battery_pct

    def _should_throttle_polling(self) -> bool:
        """Return True if host CPU, memory, or battery exceeds workstation thresholds."""
        if self.config.ac_only or self.config.min_battery_pct is not None:
            battery_pct, on_ac = self._read_battery_status()
            if self.config.ac_only and on_ac is False:
                return True
            if (
                self.config.min_battery_pct is not None
                and battery_pct is not None
                and on_ac is not True
                and battery_pct < self.config.min_battery_pct
            ):
                return True
        cpu_limit = self.config.max_cpu_pct
        if cpu_limit is None and self.config.idle_only:
            cpu_limit = 50.0
        mem_limit = self.config.max_memory_mb
        if cpu_limit is None and mem_limit is None:
            return False
        telemetry = self._collect_host_telemetry()
        cpu_pct = telemetry.get("cpu_utilization_pct")
        if (
            cpu_limit is not None
            and isinstance(cpu_pct, (int, float))
            and cpu_pct > cpu_limit
        ):
            return True
        mem_used = telemetry.get("memory_used_mb")
        return bool(
            mem_limit is not None
            and isinstance(mem_used, (int, float))
            and mem_used > mem_limit
        )

    async def release_active_leases(self, client: httpx.AsyncClient) -> int:
        """Best-effort fast release of active leases on suspend or shutdown.

        Args:
            client: Active HTTP client.

        Returns:
            Number of leases released back to the controller.
        """
        released = 0
        for lease_id in list(self._active_leases):
            url = f"{self.config.controller_url}/worker/{self.config.worker_id}/lease/{lease_id}/report"
            with contextlib.suppress(httpx.HTTPError, OSError):
                resp = await client.post(
                    url,
                    json={"outcome": "PREEMPTED", "summary": "worker_suspend_or_exit"},
                    headers=self._headers(),
                )
                if resp.status_code < 400:
                    released += 1
        return released

    def stop(self) -> None:
        """Signal the worker agent to terminate the execution loop."""
        self._stop_event.set()

    async def register(self, client: httpx.AsyncClient) -> bool:
        """Register this worker node with the central cluster coordinator.

        Args:
            client: Active HTTP client.

        Returns:
            True if registration succeeded, False otherwise.
        """
        url = f"{self.config.controller_url}/worker/register"
        payload = WorkerRegistration(
            worker_id=self.config.worker_id,
            hostname=self.config.hostname,
            ip_address=self.config.ip_address,
            ocpus=self.config.ocpus,
            memory_mb=self.config.memory_mb,
            labels=dict(self.config.labels),
            trust_tier=TrustTier(self.config.trust_tier),
            owner_id=self.config.owner_id,
            team_id=self.config.team_id,
            requested_admin=self.config.requested_admin,
            lease_ttl_seconds=self.config.lease_ttl_seconds,
        ).model_dump(mode="json")

        try:
            resp = await client.post(url, json=payload, headers=self._headers())
            if resp.status_code != 201:
                return False
            with contextlib.suppress(ValueError, TypeError):
                data = resp.json()
                if isinstance(data, dict):
                    assigned_id = data.get("worker_id")
                    if isinstance(assigned_id, str) and assigned_id.strip():
                        self.config.worker_id = assigned_id.strip()
                    assigned_tier = data.get("trust_tier")
                    if isinstance(assigned_tier, str) and assigned_tier.strip():
                        self.config.trust_tier = assigned_tier.strip().upper()
                    assigned_pool = data.get("pool")
                    if isinstance(assigned_pool, str) and assigned_pool.strip():
                        self.config.labels["pool"] = assigned_pool.strip().lower()
            if callable(self._on_registered):
                self._on_registered(
                    self.config.worker_id,
                    self.config.labels.get("pool", ""),
                    self.config.trust_tier,
                )
            return True
        except Exception:
            return False

    async def deregister(self, client: httpx.AsyncClient) -> bool:
        """Gracefully remove this worker from the coordinator on explicit leave/exit."""
        url = f"{self.config.controller_url}/worker/{self.config.worker_id}/deregister"
        with contextlib.suppress(httpx.HTTPError, OSError):
            resp = await client.post(url, headers=self._headers())
            return resp.status_code < 400
        return False

    def _collect_host_telemetry(self) -> dict[str, Any]:
        """Collect lightweight live host CPU, load average, RAM, and scratch disk telemetry."""
        telemetry: dict[str, Any] = {}
        with contextlib.suppress(OSError):
            loads = os.getloadavg()
            telemetry["load_average"] = [
                round(loads[0], 2),
                round(loads[1], 2),
                round(loads[2], 2),
            ]
            cpu_count = max(1, os.cpu_count() or self.config.ocpus or 1)
            telemetry["cpu_utilization_pct"] = round(
                min(100.0, (loads[0] / cpu_count) * 100.0), 1
            )

        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            with contextlib.suppress(OSError, ValueError):
                vals: dict[str, int] = {}
                for line in meminfo.read_text(encoding="utf-8").splitlines():
                    if line.startswith(("MemTotal:", "MemAvailable:")):
                        key, rest = line.split(":", 1)
                        vals[key] = int(rest.strip().split()[0])
                if "MemTotal" in vals:
                    total_mb = vals["MemTotal"] // 1024
                    avail_mb = vals.get("MemAvailable", 0) // 1024
                    telemetry["memory_total_mb"] = total_mb
                    telemetry["memory_used_mb"] = max(0, total_mb - avail_mb)

        with contextlib.suppress(OSError):
            scratch_path = self.config.scratch_dir or Path(tempfile.gettempdir())
            usage = shutil.disk_usage(scratch_path)
            telemetry["scratch_total_mb"] = usage.total // (1024 * 1024)
            telemetry["scratch_used_mb"] = usage.used // (1024 * 1024)
        return telemetry

    async def heartbeat(self, client: httpx.AsyncClient) -> bool:
        """Send pulse to renew active leases on the coordinator.

        Args:
            client: Active HTTP client.

        Returns:
            True if heartbeat was acknowledged, False otherwise.

        Notes/Architectural Intent:
            Self-heals after controller restarts (which reset in-memory worker
            registrations) by re-registering automatically on HTTP 404 and
            retrying the heartbeat once.
        """
        url = f"{self.config.controller_url}/worker/{self.config.worker_id}/heartbeat"
        payload: dict[str, Any] = {
            "active_lease_ids": list(self._active_leases),
            **self._collect_host_telemetry(),
        }
        try:
            resp = await client.post(url, json=payload, headers=self._headers())
            if resp.status_code == 404 and await self.register(client):
                resp = await client.post(url, json=payload, headers=self._headers())
            if resp.status_code != 200:
                return False
            await self._handle_heartbeat_cancellations(resp)
            return True
        except Exception:
            return False

    async def _handle_heartbeat_cancellations(self, resp: httpx.Response) -> None:
        """Terminate any active subprocess whose lease was cancelled on coordinator."""
        payload_data: Any = None
        with contextlib.suppress(Exception):
            payload_data = resp.json()
        if not isinstance(payload_data, dict):
            return
        cancelled_ids = payload_data.get("cancelled_lease_ids")
        if not isinstance(cancelled_ids, list):
            return
        for raw_lid in cancelled_ids:
            lid = str(raw_lid)
            self._cancelled_leases.add(lid)
            proc = self._active_procs.get(lid)
            if proc is not None:
                await _terminate_process_group(proc)

    async def lease_slice(self, client: httpx.AsyncClient) -> SliceLease | None:
        """Long-poll the coordinator to lease the next pending test slice.

        Args:
            client: Active HTTP client.

        Returns:
            Granted SliceLease, or None if queue is currently empty.
        """
        url = f"{self.config.controller_url}/worker/{self.config.worker_id}/lease"
        payload = {
            "available_ocpus": self.config.ocpus,
            "timeout_seconds": self.config.poll_timeout_seconds,
        }
        try:
            resp = await client.post(
                url,
                json=payload,
                headers=self._headers(),
                timeout=self.config.poll_timeout_seconds + 5.0,
            )
            if resp.status_code == 200 and resp.content:
                data = resp.json()
                return SliceLease.model_validate(data)
            return None
        except Exception:
            return None

    async def report_slice(
        self, client: httpx.AsyncClient, report: SliceReportPayload
    ) -> bool:
        """Report completed slice outcomes to the central cluster coordinator.

        Args:
            client: Active HTTP client.
            report: SliceReportPayload instance.

        Returns:
            True if report was accepted, False otherwise.
        """
        url = f"{self.config.controller_url}/worker/{self.config.worker_id}/report"
        try:
            resp = await client.post(
                url,
                json=report.model_dump(mode="json"),
                headers=self._headers(),
            )
            return resp.status_code == 200
        except Exception:
            return False

    async def run_step(self, client: httpx.AsyncClient) -> bool:
        """Execute one pull-lease-run-report cycle.

        Args:
            client: Active HTTP client.

        Returns:
            True if a task was leased and processed, False if queue was empty.
        """
        lease = await self.lease_slice(client)
        if lease is None:
            return False

        self._active_leases.add(lease.lease_id)
        try:
            try:
                report = await self.execute_slice(lease, client)
            except Exception as exc:
                report = SliceReportPayload(
                    lease_id=lease.lease_id,
                    slice_id=lease.task.slice_id,
                    worker_id=self.config.worker_id,
                    exit_code=1,
                    error_message=f"Worker execution error: {exc}",
                    duration_seconds=0.001,
                )
            await self.report_slice(client, report)
            return True
        finally:
            self._active_leases.discard(lease.lease_id)

    async def _run_heartbeat_loop(self, client: httpx.AsyncClient) -> None:
        """Periodic heartbeat sender running in background task.

        Args:
            client: Active HTTP client.
        """
        while not self._stop_event.is_set():
            await asyncio.sleep(self.config.heartbeat_interval_seconds)
            if self._stop_event.is_set():
                break
            await self.heartbeat(client)

    def _cleanup_agent_scratch(self) -> None:
        """Remove ephemeral scratch directories allocated by this agent."""
        base_dir = self.config.scratch_dir or (
            Path("/tmp/hexaqueue-worker") / self.config.worker_id
        )
        if base_dir.exists():
            shutil.rmtree(base_dir, ignore_errors=True)

    async def run(self) -> None:
        """Execute worker agent daemon lifecycle until idle timeout or stop signal.

        Raises:
            RuntimeError: If initial registration with coordinator fails after retries.
        """
        client = self._custom_client or httpx.AsyncClient()
        consecutive_idle_seconds = 0.0
        heartbeat_task = None
        try:
            registered = False
            for _ in range(10):
                if self._stop_event.is_set():
                    return
                registered = await self.register(client)
                if registered:
                    break
                await asyncio.sleep(2.0)

            if not registered:
                raise RuntimeError(
                    f"Worker {self.config.worker_id} failed to register with coordinator "
                    f"at {self.config.controller_url} after 10 attempts"
                )

            heartbeat_task = asyncio.create_task(self._run_heartbeat_loop(client))

            while not self._stop_event.is_set():
                if self._should_throttle_polling():
                    await asyncio.sleep(min(self.config.poll_timeout_seconds, 5.0))
                    continue
                concurrency = max(1, self.config.max_jobs)
                if concurrency == 1:
                    processed = await self.run_step(client)
                else:
                    results = await asyncio.gather(
                        *(self.run_step(client) for _ in range(concurrency))
                    )
                    processed = any(results)
                consecutive_idle_seconds = (
                    0.0
                    if processed
                    else (consecutive_idle_seconds + self.config.poll_timeout_seconds)
                )
                if (
                    self.config.idle_timeout_seconds > 0.0
                    and consecutive_idle_seconds >= self.config.idle_timeout_seconds
                ):
                    break
        finally:
            for active_proc in list(self._active_procs.values()):
                with contextlib.suppress(Exception):
                    await _terminate_process_group(active_proc)
            self._active_procs.clear()

            if heartbeat_task is not None:
                heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat_task

            if self._stop_event.is_set():
                await self.release_active_leases(client)
                await self.deregister(client)

            self._cleanup_agent_scratch()

            if self._custom_client is None:
                await client.aclose()


def main() -> None:
    """Execute autonomous worker agent lifecycle from process environment.

    Notes/Architectural Intent:
        Standard entrypoint for execution via `python -m hexaqueue_worker.adapters.agent`
        or systemd background service inside burst worker VMs.
    """
    config = WorkerAgentConfig.from_env()
    agent = WorkerAgent(config=config)
    asyncio.run(agent.run())


if __name__ == "__main__":
    main()


__all__ = [
    "main",
    "WorkerAgent",
    "WorkerAgentConfig",
]
