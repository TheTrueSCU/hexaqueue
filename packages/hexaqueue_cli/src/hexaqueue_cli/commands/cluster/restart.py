"""Admin-only ``hq cluster restart`` command with graceful drain and ``--now`` mode.

Notes/Architectural Intent:
    Coordinates safe full-cluster restarts across ``hexaqueue.service``,
    ``hexaqueue-dashboard.service``, and ``hexaqueue-worker.service`` while
    pausing/resuming job intake and recording maintenance window markers for
    the Dashboard Activity Timeline.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import typer

from hexaqueue_cli.commands.cluster.app import app, console
from hexaqueue_cli.commands.cluster.intake_notify import _cluster_api_request
from hexaqueue_cli.commands.cluster.ops import _SYSTEMD_UNIT_ALIASES
from hexaqueue_cli.commands.cluster.ssh import (
    _poll_health,
    _resolve_admin_target,
    _resolve_cluster_endpoint,
)


def _record_maintenance_event(
    server_url: str,
    *,
    started_at: str,
    ended_at: str | None,
    mode: str,
    reason: str,
    token: str | None,
) -> None:
    """Best-effort POST to ``/v1/cluster/maintenance`` for timeline markers."""
    try:
        _cluster_api_request(
            "POST",
            server_url,
            "/v1/cluster/maintenance",
            payload={
                "started_at": started_at,
                "ended_at": ended_at,
                "mode": mode,
                "reason": reason,
            },
            token=token,
            admin_token=os.environ.get("HEXAQUEUE_ADMIN_TOKEN"),
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[dim]Warning: failed to record maintenance marker: {exc}[/dim]")


def _wait_for_running_jobs_drain(
    server_url: str,
    *,
    timeout_seconds: float,
    poll_interval: float,
    token: str | None,
) -> int:
    """Poll ``/v1/jobs?state=RUNNING`` until drained or timeout expires."""
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while True:
        data = _cluster_api_request(
            "GET",
            server_url,
            "/v1/jobs?state=RUNNING",
            token=token,
            admin_token=os.environ.get("HEXAQUEUE_ADMIN_TOKEN"),
        )
        running = len(data) if isinstance(data, list) else int(data.get("total", 0))
        if running == 0:
            return 0
        if time.monotonic() >= deadline:
            return running
        console.print(
            f"[dim]Draining... {running} running job(s) remaining (waiting {poll_interval:.0f}s).[/dim]"
        )
        time.sleep(max(0.1, poll_interval))


def _restart_systemd_units(
    units: tuple[str, ...],
    *,
    target_host: str,
    target_user: str,
    target_key: str | None,
) -> subprocess.CompletedProcess[str]:
    """Execute ``sudo systemctl restart`` for cluster units over operator SSH."""
    ssh_cmd = [
        "ssh",
        "-T",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    if target_key:
        key_path = Path(target_key).expanduser()
        if key_path.exists():
            ssh_cmd.extend(["-i", str(key_path)])
    quoted = " ".join(shlex.quote(u) for u in units)
    ssh_cmd.extend([f"{target_user}@{target_host}", f"sudo systemctl restart {quoted}"])
    return subprocess.run(ssh_cmd, capture_output=True, text=True, check=False)


def _toggle_cluster_intake(
    server_url: str,
    *,
    accepting_jobs: bool,
    reason: str,
    token: str | None,
) -> None:
    """Pause or resume cluster job intake via ``POST /v1/cluster/intake``."""
    _cluster_api_request(
        "POST",
        server_url,
        "/v1/cluster/intake",
        payload={"accepting_jobs": accepting_jobs, "reason": reason},
        token=token,
        admin_token=os.environ.get("HEXAQUEUE_ADMIN_TOKEN"),
    )


@app.command("restart")
def restart_cluster_cmd(
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Explicitly assert administrative elevation (required)",
    ),
    now: bool = typer.Option(
        False,
        "--now",
        help="Restart immediately without waiting for RUNNING jobs to drain",
    ),
    confirm: bool = typer.Option(
        False,
        "--confirm",
        help="Skip interactive confirmation prompt required for --now mode",
    ),
    timeout: float = typer.Option(
        300.0,
        "--timeout",
        help="Maximum seconds to wait for RUNNING jobs to drain in default mode",
    ),
    poll_interval: float = typer.Option(
        5.0,
        "--poll-interval",
        help="Seconds between drain polling checks",
    ),
    reason: str = typer.Option(
        "operator cluster restart",
        "--reason",
        help="Audit/maintenance window reason recorded for timeline markers",
    ),
    profile: str | None = typer.Option(None, "--profile", "-p", help="Cluster profile"),
    host: str | None = typer.Option(None, "--host", help="Remote cluster host IP"),
    user: str | None = typer.Option(None, "--user", help="Administrative SSH user"),
    key: str | None = typer.Option(None, "--key", help="Operator SSH private key path"),
    url: str | None = typer.Option(None, "--url", help="Controller URL"),
    token: str | None = typer.Option(
        None, "--token", envvar="HEXAQUEUE_CI_TOKEN", help="Bearer auth token"
    ),
) -> None:
    """Safely drain, restart all cluster services, and restore intake (admin required).

    Args:
        admin: Required safety flag asserting administrative elevation.
        now: Skip graceful drain and restart immediately.
        confirm: Non-interactive confirmation required when ``--now`` is set.
        timeout: Maximum seconds to wait for ``RUNNING`` jobs to drain.
        poll_interval: Polling interval in seconds during drain.
        reason: Reason recorded on the intake pause and timeline maintenance marker.
        profile: Optional runner/cluster profile name.
        host: Optional remote host override.
        user: Optional administrative SSH user override.
        key: Optional SSH private key path override.
        url: Optional controller URL override.
        token: Optional bearer auth token.

    Raises:
        typer.Exit: With code 1 on failed safety checks, drain timeout, SSH error,
            or readiness recovery failure.
    """
    if not admin:
        console.print(
            "[bold red]Safety gate:[/] restarting the cluster requires --admin."
        )
        raise typer.Exit(code=1)
    if (
        now
        and not confirm
        and (
            not sys.stdin.isatty()
            or not typer.confirm(
                "Restart all cluster services immediately without draining RUNNING jobs?"
            )
        )
    ):
        console.print(
            "[bold red]Aborted:[/] --now requires --confirm or interactive approval."
        )
        raise typer.Exit(code=1)

    target_host, target_user, target_key = _resolve_admin_target(
        profile=profile, host=host, user=user, key=key
    )
    if target_user == "hexaqueue-ci":
        console.print(
            "[bold red]SSH boundary violation:[/] zero-trust tunnel user 'hexaqueue-ci' cannot restart cluster services."
        )
        raise typer.Exit(code=1)

    server_url, _ = _resolve_cluster_endpoint(profile, url)
    started_at = datetime.now(UTC).isoformat()
    mode = "now" if now else "drain"

    _toggle_cluster_intake(server_url, accepting_jobs=False, reason=reason, token=token)
    _record_maintenance_event(
        server_url,
        started_at=started_at,
        ended_at=None,
        mode=mode,
        reason=reason,
        token=token,
    )

    if not now:
        remaining = _wait_for_running_jobs_drain(
            server_url,
            timeout_seconds=timeout,
            poll_interval=poll_interval,
            token=token,
        )
        if remaining > 0:
            console.print(
                f"[bold red]Drain timed out:[/] {remaining} job(s) still RUNNING; intake remains paused."
            )
            raise typer.Exit(code=1)

    units = (
        _SYSTEMD_UNIT_ALIASES["controller"],
        _SYSTEMD_UNIT_ALIASES["dashboard"],
        _SYSTEMD_UNIT_ALIASES["worker"],
    )
    proc = _restart_systemd_units(
        units,
        target_host=target_host,
        target_user=target_user,
        target_key=target_key,
    )
    if proc.returncode != 0:
        console.print(
            f"[bold red]Failed to restart cluster services:[/] {proc.stderr.strip() or f'exit {proc.returncode}'}"
        )
        raise typer.Exit(code=proc.returncode or 1)

    ok, _, elapsed_ms = _poll_health(
        f"{server_url.rstrip('/')}/health/ready", timeout_seconds=30.0
    )
    if not ok:
        console.print(
            "[bold red]✖ Cluster services restarted, but /health/ready did not recover in time.[/]"
        )
        raise typer.Exit(code=1)

    _toggle_cluster_intake(
        server_url,
        accepting_jobs=True,
        reason="cluster restart complete",
        token=token,
    )
    _record_maintenance_event(
        server_url,
        started_at=started_at,
        ended_at=datetime.now(UTC).isoformat(),
        mode=mode,
        reason=reason,
        token=token,
    )
    console.print(
        f"[bold green]✓ Cluster restarted ({mode}) and ready in {elapsed_ms:.2f} ms.[/]"
    )


__all__ = [
    "restart_cluster_cmd",
]
