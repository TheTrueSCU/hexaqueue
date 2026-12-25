"""Distributed test slice dispatch, SSH tunnel, and terminal summary."""

import asyncio
import contextlib
import os
import signal
import threading
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from urllib.parse import urlparse

import pytest

from pytest_hexaqueue.infra.plugin.coverage import (
    _normalize_cov_sources,
    _resolve_git_context,
    _stage_workspace_collateral,
    _unpack_slice_coverage,
    discover_and_merge_env,
)
from pytest_hexaqueue.infra.plugin.options import (
    _CLIENT_KEY,
    _CONFIG_KEY,
    _HYBRID_COUNTS_KEY,
    _REPORTS_KEY,
    _SLICES_KEY,
    _is_hexaqueue_enabled,
)

if TYPE_CHECKING:
    from pytest_hexaqueue.domain.outcome import SliceOutcomeReport
    from pytest_hexaqueue.domain.slice import TestRunSession, TestSliceSpec
    from pytest_hexaqueue.ports.client import HexaqueueTestDispatchPort


def _build_test_report_item(
    out: Any,
    item: pytest.Item | None,
) -> pytest.TestReport:
    """Construct a pytest TestReport from a slice outcome item and session item.

    Args:
        out: TestOutcomeItem reporting execution outcome and captured streams.
        item: Optional matched pytest Item from collection.

    Returns:
        Configured pytest.TestReport instance.

    Raises:
        None.

    Notes/Architectural Intent:
        Preserves test location and keyword tags while materializing captured
        subprocess stdout and stderr onto longrepr on test failure.
    """
    location = item.location if item is not None else (out.nodeid, 0, out.nodeid)
    keywords = dict.fromkeys(item.keywords, 1) if item is not None else {}
    outcome_literal: Literal["passed", "failed", "skipped"] = (
        "passed"
        if out.outcome == "passed"
        else ("skipped" if out.outcome == "skipped" else "failed")
    )
    error_msg: str | None = None
    if outcome_literal == "failed":
        parts = [p for p in (out.stderr, out.stdout) if p]
        error_msg = "\n".join(parts) if parts else None

    return pytest.TestReport(
        nodeid=out.nodeid,
        location=location,
        keywords=cast("Any", keywords),
        outcome=outcome_literal,
        longrepr=out.longrepr or error_msg,
        when="call",
        duration=out.duration_seconds,
    )


def _notify_session_reports(
    session: pytest.Session, reports: list["SliceOutcomeReport"]
) -> None:
    """Propagate distributed slice outcomes to pytest session and terminal reporters."""
    total_failed = sum(r.failed_count for r in reports)
    session.testsfailed = getattr(session, "testsfailed", 0) + total_failed
    if total_failed > 0:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    else:
        session.exitstatus = pytest.ExitCode.OK

    from pytest_hexaqueue.infra.plugin.options import _normalize_nodeid_for_cwd

    items_by_nodeid: dict[str, pytest.Item] = {}
    for item in session.items:
        items_by_nodeid[item.nodeid] = item
        items_by_nodeid[_normalize_nodeid_for_cwd(item)] = item
    for rep in reports:
        for out in rep.outcomes:
            tr = _build_test_report_item(out, items_by_nodeid.get(out.nodeid))
            session.config.hook.pytest_runtest_logreport(report=tr)


def _resolve_session_params(
    session: pytest.Session,
) -> tuple[str, str | None, str, bool, bool, bool, str | None]:
    """Resolve cluster URL, authentication token, pool, tier, and container execution options.

    Args:
        session: Active pytest test session.

    Returns:
        Tuple of (server_url, api_token, pool, free_tier, allow_fallback, is_container, worker_image).

    Raises:
        None.

    Notes/Architectural Intent:
        Centralizes profile extraction from stash with fallback to command-line options
        while enforcing zero-cost free-tier defaults.
    """
    resolved = session.config.stash.get(_CONFIG_KEY, None)
    if resolved is not None:
        return (
            resolved.server_url,
            resolved.api_token,
            resolved.pool,
            resolved.free_tier,
            resolved.fallback,
            resolved.mode == "container",
            resolved.container.image,
        )
    server_url = (
        session.config.getoption(
            "hexaqueue_server_url", default="http://127.0.0.1:8000"
        )
        or "http://127.0.0.1:8000"
    )
    api_token = session.config.getoption("hexaqueue_api_token", default=None)
    pool = session.config.getoption("hexaqueue_pool", default="default") or "default"
    free_tier = not bool(session.config.getoption("hexaqueue_paid", default=False))
    opt_fallback = session.config.getoption("hexaqueue_fallback", default=True)
    allow_fallback = True if opt_fallback is None else bool(opt_fallback)
    is_container = bool(session.config.getoption("hexaqueue_container", default=False))
    worker_image = session.config.getoption("hexaqueue_worker_image", default=None)
    return (
        server_url,
        api_token,
        pool,
        free_tier,
        allow_fallback,
        is_container,
        worker_image,
    )


def _build_tunnel_command(resolved: Any) -> list[str] | None:
    """Build foreground SSH port-forwarding command if a remote host is configured."""
    env = discover_and_merge_env()
    host = getattr(resolved, "host", None) or env.get("HEXAQUEUE_CLUSTER_HOST")
    if not host:
        return None
    user = (
        getattr(resolved, "ssh_user", None)
        or env.get("HEXAQUEUE_SSH_USER")
        or "hexaqueue-ci"
    )
    key = getattr(resolved, "ssh_key", None) or env.get("HEXAQUEUE_SSH_KEY")
    ssh_port = getattr(resolved, "ssh_port", None) or 22
    remote_port = getattr(resolved, "remote_port", None) or 8000
    server_url = getattr(resolved, "server_url", "http://127.0.0.1:8000")
    local_port = urlparse(server_url).port or 8000

    cmd = [
        "ssh",
        "-N",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "ServerAliveInterval=15",
        "-p",
        str(ssh_port),
        "-L",
        f"{local_port}:localhost:{remote_port}",
    ]
    if key:
        expanded = Path(key).expanduser()
        if expanded.is_file():
            cmd.extend(["-i", str(expanded)])
    cmd.append(f"{user}@{host}")
    return cmd


@contextlib.asynccontextmanager
async def _managed_ssh_tunnel(
    resolved: Any,
    client: "HexaqueueTestDispatchPort",
) -> Any:
    """Ensure cluster reachability, opening an ephemeral SSH tunnel when host is configured."""
    if await client.health_check():
        yield True
        return

    from pytest_hexaqueue.adapters.client import HexaqueueTestDispatchClient

    cmd = (
        _build_tunnel_command(resolved)
        if resolved is not None and isinstance(client, HexaqueueTestDispatchClient)
        else None
    )
    if not cmd:
        yield False
        return

    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        healthy = False
        for _ in range(24):
            if proc.returncode is not None:
                break
            if await client.health_check():
                healthy = True
                break
            await asyncio.sleep(0.25)
        yield healthy
    except Exception:
        yield False
    finally:
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), timeout=2.0)


def _get_session_id_file() -> Path | None:
    """Resolve optional ``HEXAQUEUE_SESSION_ID_FILE`` path for CI cleanup."""
    raw = os.environ.get("HEXAQUEUE_SESSION_ID_FILE", "").strip()
    return Path(raw) if raw else None


def _write_active_session_id(session_id: str) -> None:
    """Persist the active distributed test session ID for external cleanup."""
    sid_file = _get_session_id_file()
    if sid_file is None:
        return
    with contextlib.suppress(OSError):
        sid_file.parent.mkdir(parents=True, exist_ok=True)
        sid_file.write_text(f"{session_id}\n", encoding="utf-8")


def _clear_active_session_id(session_id: str) -> None:
    """Delete ``HEXAQUEUE_SESSION_ID_FILE`` if it holds ``session_id`` or is empty."""
    sid_file = _get_session_id_file()
    if sid_file is None or not sid_file.exists():
        return
    with contextlib.suppress(OSError):
        current = sid_file.read_text(encoding="utf-8").strip()
        if not current or current == session_id:
            sid_file.unlink()


async def _dispatch_remote_with_cancellation(
    client: "HexaqueueTestDispatchPort",
    session: "TestRunSession",
) -> list["SliceOutcomeReport"]:
    """Dispatch a remote test session with signal/error cancellation and ID tracking."""
    _write_active_session_id(session.session_id)
    cancel_state = {"done": False}
    dispatch_ok = False
    prev_handlers: dict[int, Any] = {}

    if threading.current_thread() is threading.main_thread():

        def _on_signal(_signum: int, _frame: Any) -> None:
            sync_cancel = getattr(client, "cancel_run_sync", None)
            if callable(sync_cancel):
                with contextlib.suppress(Exception):
                    cancel_state["done"] = bool(sync_cancel(session.session_id))
            raise KeyboardInterrupt

        signals_to_trap = [signal.SIGINT, signal.SIGTERM]
        if hasattr(signal, "SIGHUP"):
            signals_to_trap.append(signal.SIGHUP)
        prev_handlers = {sig: signal.signal(sig, _on_signal) for sig in signals_to_trap}

    try:
        try:
            reports = await client.dispatch_run(session)
            dispatch_ok = True
            return reports
        except (ConnectionError, TimeoutError):
            if not cancel_state["done"]:
                with contextlib.suppress(Exception):
                    cancel_state["done"] = bool(
                        await client.cancel_run(session.session_id)
                    )
            raise
        except (KeyboardInterrupt, asyncio.CancelledError):
            if not cancel_state["done"]:
                with contextlib.suppress(Exception):
                    cancel_state["done"] = bool(
                        await client.cancel_run(session.session_id)
                    )
            raise
    finally:
        for sig, handler in prev_handlers.items():
            signal.signal(sig, handler)
        if dispatch_ok or cancel_state["done"]:
            _clear_active_session_id(session.session_id)


async def _dispatch_slices_loop(
    slices: list["TestSliceSpec"],
    local_count: int,
    remote_count: int,
    local_runner: Any,
    client: "HexaqueueTestDispatchPort",
    run_session: "TestRunSession",
    cov_sources: list[str],
    server_url: str,
    allow_fallback: bool,
    resolved_config: Any = None,
) -> list["SliceOutcomeReport"] | None:
    """Execute local, remote, or hybrid slices and aggregate outcomes."""
    from pytest_hexaqueue.domain.slice import TestRunSession

    local_slices = slices[:local_count]
    remote_slices = slices[local_count:]

    # Case 1: Pure local execution
    if remote_count == 0:
        local_reports = await asyncio.gather(
            *[local_runner.execute_slice(s, cov_sources) for s in local_slices]
        )
        return list(local_reports)

    async with _managed_ssh_tunnel(resolved_config, client) as is_healthy:
        if not is_healthy:
            if allow_fallback:
                if local_count > 0:
                    fallback_reports = await asyncio.gather(
                        *[local_runner.execute_slice(s, cov_sources) for s in slices]
                    )
                    return list(fallback_reports)
                return None
            msg = f"Hexaqueue cluster at '{server_url}' is offline and fallback is disabled"
            raise ConnectionError(msg)

        # Stage workspace under test as CAS collateral for remote workers
        collateral_id = await _stage_workspace_collateral(client)

        effective_run_session = (
            run_session.model_copy(update={"collateral_id": collateral_id})
            if collateral_id is not None
            else run_session
        )

        # Case 2: Pure remote execution
        if local_count == 0:
            return await _dispatch_remote_with_cancellation(
                client, effective_run_session
            )

        # Case 3: Hybrid execution (concurrent local + remote)
        remote_run_session = TestRunSession(
            session_id=str(uuid.uuid4()),
            collateral_id=collateral_id,
            total_items=sum(len(s.test_nodeids) for s in remote_slices),
            total_slices=len(remote_slices),
            slices=remote_slices,
            server_url=server_url,
            pool=run_session.pool,
            free_tier=run_session.free_tier,
            container=run_session.container,
            container_image=run_session.container_image,
            coverage_sources=cov_sources,
            git_commit=run_session.git_commit,
            git_ref=run_session.git_ref,
        )
        local_task = asyncio.gather(
            *[local_runner.execute_slice(s, cov_sources) for s in local_slices]
        )
        remote_task = _dispatch_remote_with_cancellation(client, remote_run_session)

        local_results, remote_results = await asyncio.gather(local_task, remote_task)
        combined = list(local_results) + list(remote_results)
        combined.sort(key=lambda r: r.slice_index)
        return combined


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session: pytest.Session) -> bool | None:
    """Execute distributed test loop dispatching slices across cluster workers."""
    if not _is_hexaqueue_enabled(session.config):
        return None
    if getattr(session.config.option, "collectonly", False) is True:
        return True

    from pytest_hexaqueue.adapters.client import HexaqueueTestDispatchClient
    from pytest_hexaqueue.domain.slice import (
        TestRunSession,
        TestSliceSpec,
    )
    from pytest_hexaqueue.ports.client import HexaqueueTestDispatchPort

    slices_val = session.config.stash.get(
        _SLICES_KEY, getattr(session.config, "_hexaqueue_slices", None)
    )
    if not slices_val or not isinstance(slices_val, list):
        return None
    slices: list[TestSliceSpec] = slices_val

    local_count, remote_count = session.config.stash.get(
        _HYBRID_COUNTS_KEY, (0, len(slices))
    )
    from pytest_hexaqueue.adapters.local_runner import LocalSliceRunner

    local_runner = LocalSliceRunner(concurrency=max(1, local_count))

    (
        server_url,
        api_token,
        pool,
        free_tier,
        allow_fallback,
        is_container,
        worker_image,
    ) = _resolve_session_params(session)

    client: HexaqueueTestDispatchPort = session.config.stash.get(
        _CLIENT_KEY,
        getattr(
            session.config,
            "_hexaqueue_client",
            HexaqueueTestDispatchClient(server_url=server_url, api_token=api_token),
        ),
    )

    cov_sources: list[str] = []
    opt_cov = getattr(session.config.option, "cov_source", None)
    if opt_cov:
        cov_sources = _normalize_cov_sources([str(s) for s in opt_cov])

    active_commit, active_ref = _resolve_git_context()

    run_session = TestRunSession(
        session_id=str(uuid.uuid4()),
        total_items=len(session.items),
        total_slices=len(slices),
        slices=slices,
        server_url=server_url,
        pool=pool,
        free_tier=free_tier,
        container=is_container,
        container_image=worker_image,
        coverage_sources=cov_sources,
        git_commit=active_commit,
        git_ref=active_ref,
    )

    resolved_cfg = session.config.stash.get(_CONFIG_KEY, None)
    try:
        reports = asyncio.run(
            _dispatch_slices_loop(
                slices=slices,
                local_count=local_count,
                remote_count=remote_count,
                local_runner=local_runner,
                client=client,
                run_session=run_session,
                cov_sources=cov_sources,
                server_url=server_url,
                allow_fallback=allow_fallback,
                resolved_config=resolved_cfg,
            )
        )
    except Exception as exc:
        if allow_fallback:
            return None
        raise exc

    if reports is None:
        # Fall back to standard local execution
        return None

    session.config.stash[_REPORTS_KEY] = reports
    if cov_sources:
        _unpack_slice_coverage(reports)

    _notify_session_reports(session, reports)
    return True


def pytest_terminal_summary(
    terminalreporter: Any,
    exitstatus: int,
    config: pytest.Config,
) -> None:
    """Format and print distributed execution telemetry summary."""
    if not _is_hexaqueue_enabled(config):
        return

    from pytest_hexaqueue.domain.outcome import SliceOutcomeReport

    reports_val = config.stash.get(
        _REPORTS_KEY, getattr(config, "_hexaqueue_reports", None)
    )
    if not reports_val or not isinstance(reports_val, list):
        return
    reports: list[SliceOutcomeReport] = reports_val

    terminalreporter.section("Hexaqueue Distributed Execution Summary")
    resolved = config.stash.get(_CONFIG_KEY, None)
    free_tier = (
        resolved.free_tier
        if resolved
        else not bool(config.getoption("hexaqueue_paid", default=False))
    )
    is_container = (
        (resolved.mode == "container")
        if resolved
        else config.getoption("hexaqueue_container", default=False)
    )
    profile_name = config.getoption("hexaqueue_profile", default=None)
    profile_label = f" [Profile: {profile_name}]" if profile_name else ""
    container_label = " (Containerized)" if is_container else ""
    tier_label = " (Verified $0.00 Multi-CSP Free-Tier)" if free_tier else ""

    local_count = sum(1 for r in reports if r.provider == "LOCAL")
    remote_count = len(reports) - local_count
    if local_count > 0 and remote_count > 0:
        topology_label = (
            f"Topology: {len(reports)} Hybrid Slices ({local_count} Local Workstation + "
            f"{remote_count} Remote Cluster){profile_label}{container_label}{tier_label}"
        )
    elif local_count > 0 and remote_count == 0:
        topology_label = f"Topology: {len(reports)} Local Slices{profile_label}{container_label}{tier_label}"
    else:
        topology_label = f"Topology: {len(reports)} Remote Slices{profile_label}{container_label}{tier_label}"

    terminalreporter.write_line(topology_label)
    for rep in reports:
        prov_label = f" [{rep.provider}]" if rep.provider else ""
        terminalreporter.write_line(
            f"  • {rep.slice_id}{prov_label} -> Worker '{rep.worker_id}': "
            f"{rep.passed_count} passed, {rep.failed_count} failed "
            f"({rep.duration_seconds:.2f}s)"
        )
