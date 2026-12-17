"""Cluster budget, service restart, metrics, and infra log CLI subcommands."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import typer
import yaml
from rich.panel import Panel
from rich.table import Table

from hexaqueue_cli.commands.cluster.app import app, console
from hexaqueue_cli.commands.cluster.intake_notify import _cluster_api_request
from hexaqueue_cli.commands.cluster.ssh import (
    _poll_health,
    _resolve_admin_target,
    _resolve_cluster_endpoint,
)
from hexaqueue_cli.infra.options import format_option, resolve_format

_SYSTEMD_UNIT_ALIASES: dict[str, str] = {
    "controller": "hexaqueue.service",
    "worker": "hexaqueue-worker.service",
    "dashboard": "hexaqueue-dashboard.service",
}

budget_app = typer.Typer(
    name="budget",
    help="Inspect or update burst-pool credit pacing budget strategy",
    no_args_is_help=True,
)
app.add_typer(budget_app, name="budget")

service_app = typer.Typer(
    name="service",
    help="Manage remote cluster systemd services over operator SSH",
    no_args_is_help=True,
)
app.add_typer(service_app, name="service")


def _render_budget_table(data: dict[str, Any]) -> None:
    """Render Rich summary table for ``/v1/budget/strategy`` payload."""
    table = Table(title="Hexaqueue Cluster Budget Strategy", border_style="cyan")
    table.add_column("Property", style="bold cyan")
    table.add_column("Value", style="green")
    for key, label in (
        ("strategy", "Strategy"),
        ("configured", "Configured"),
        ("spendable_remaining_usd", "Spendable Remaining (USD)"),
        ("daily_cap_usd", "Daily Cap (USD)"),
        ("daily_allowance_usd", "Daily Allowance (USD)"),
        ("recommended_max_nodes", "Recommended Max Nodes"),
        ("total_credits_usd", "Total Credits (USD)"),
        ("spent_credits_usd", "Spent Credits (USD)"),
        ("reserve_credits_usd", "Reserve Credits (USD)"),
        ("hourly_cost_per_node_usd", "Hourly Cost/Node (USD)"),
        ("is_expired", "Expired"),
    ):
        if key in data and data[key] is not None:
            table.add_row(label, str(data[key]))
    console.print(table)


@budget_app.command("show")
def budget_show_cmd(
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Active runner profile name"
    ),
    url: str | None = typer.Option(
        None, "--url", "-u", help="Explicit Hexaqueue controller URL override"
    ),
    token: str | None = typer.Option(
        None, "--token", envvar="HEXAQUEUE_CI_TOKEN", help="Bearer auth token"
    ),
    format_type: str = format_option(),
) -> None:
    """Inspect active cluster burst-pool budget strategy and remaining credits.

    Args:
        profile: Active runner profile name.
        url: Explicit controller URL override.
        token: Optional bearer authentication token.
        format_type: Output serialization format.

    Raises:
        typer.Exit: With code 1 if the controller rejects or fails the request.
    """
    server_url, _ = _resolve_cluster_endpoint(profile, url)
    resolved_fmt = resolve_format(format_type)
    try:
        data = _cluster_api_request(
            "GET",
            server_url,
            "/v1/budget/strategy",
            token=token,
            admin_token=os.environ.get("HEXAQUEUE_ADMIN_TOKEN"),
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to fetch budget strategy:[/] {exc}")
        raise typer.Exit(code=1) from None

    if resolved_fmt == "json":
        sys.stdout.write(json.dumps(data, indent=2) + "\n")
        return
    if resolved_fmt == "yaml":
        sys.stdout.write(yaml.safe_dump(data, sort_keys=False))
        return
    _render_budget_table(data)


@budget_app.command("set")
def budget_set_cmd(
    strategy: str = typer.Option(
        ...,
        "--strategy",
        help="Target budget strategy mode (e.g. LINEAR_CREDIT_PACING, FREE_TIER_ONLY)",
    ),
    daily_cap_usd: float | None = typer.Option(
        None, "--daily-cap", help="Optional daily USD spend cap"
    ),
    total_credits_usd: float | None = typer.Option(
        None, "--total-credits", help="Optional total credit allocation in USD"
    ),
    reserve_credits_usd: float | None = typer.Option(
        None, "--reserve-credits", help="Optional safety reserve credits in USD"
    ),
    hourly_cost_per_node_usd: float | None = typer.Option(
        None, "--hourly-cost", help="Optional hourly USD cost per node"
    ),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Explicitly assert Mode 1 administrative elevation (required)",
    ),
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Active runner profile name"
    ),
    url: str | None = typer.Option(
        None, "--url", "-u", help="Explicit Hexaqueue controller URL override"
    ),
    token: str | None = typer.Option(
        None, "--token", envvar="HEXAQUEUE_CI_TOKEN", help="Bearer auth token"
    ),
    format_type: str = format_option(),
) -> None:
    """Update the active cluster burst-pool budget strategy (admin required).

    Args:
        strategy: Target budget strategy mode.
        daily_cap_usd: Optional daily spend cap in USD.
        total_credits_usd: Optional total credit allocation in USD.
        reserve_credits_usd: Optional safety reserve credits in USD.
        hourly_cost_per_node_usd: Optional hourly USD cost per burst node.
        admin: Required Mode 1 elevation flag.
        profile: Active runner profile name.
        url: Explicit controller URL override.
        token: Optional bearer authentication token.
        format_type: Output serialization format.

    Raises:
        typer.Exit: With code 1 if ``--admin`` is omitted or server denies access (403).
    """
    if not admin:
        console.print(
            "[bold red]Permission denied:[/] updating cluster budget strategy requires --admin elevation."
        )
        raise typer.Exit(code=1)

    server_url, _ = _resolve_cluster_endpoint(profile, url)
    resolved_fmt = resolve_format(format_type)
    payload: dict[str, Any] = {"strategy": strategy}
    if daily_cap_usd is not None:
        payload["daily_cap_usd"] = daily_cap_usd
    if total_credits_usd is not None:
        payload["total_credits_usd"] = total_credits_usd
    if reserve_credits_usd is not None:
        payload["reserve_credits_usd"] = reserve_credits_usd
    if hourly_cost_per_node_usd is not None:
        payload["hourly_cost_per_node_usd"] = hourly_cost_per_node_usd

    try:
        data = _cluster_api_request(
            "PUT",
            server_url,
            "/v1/budget/strategy",
            token=token,
            admin_token=os.environ.get("HEXAQUEUE_ADMIN_TOKEN"),
            payload=payload,
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to update budget strategy:[/] {exc}")
        raise typer.Exit(code=1) from None

    if resolved_fmt == "json":
        sys.stdout.write(json.dumps(data, indent=2) + "\n")
        return
    if resolved_fmt == "yaml":
        sys.stdout.write(yaml.safe_dump(data, sort_keys=False))
        return
    _render_budget_table(data)


@service_app.command("restart")
def service_restart_cmd(
    target: str = typer.Argument(
        ...,
        help="Managed service to restart: controller | worker | dashboard",
    ),
    admin: bool = typer.Option(
        False,
        "--admin",
        help="Explicitly confirm destructive host systemd restart (required)",
    ),
    wait: bool = typer.Option(
        True,
        "--wait/--no-wait",
        help="Wait for /health/ready after restarting controller",
    ),
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="Runner profile specifying target host and keys"
    ),
    host: str | None = typer.Option(
        None, "--host", "-h", help="Target remote cluster host IP or hostname"
    ),
    user: str | None = typer.Option(
        None, "--user", "-u", help="Administrative SSH user (default: ubuntu)"
    ),
    key: str | None = typer.Option(
        None, "--key", "-i", help="Path to operator SSH private key"
    ),
    url: str | None = typer.Option(
        None, "--url", help="Controller URL for post-restart /health/ready check"
    ),
) -> None:
    """Restart a managed systemd service on the cluster host via operator SSH.

    Args:
        target: Service alias (``controller``, ``worker``, or ``dashboard``).
        admin: Required safety confirmation flag for host-level restart.
        wait: Whether to poll ``/health/ready`` after restarting ``controller``.
        profile: Runner profile specifying target host and keys.
        host: Target remote cluster host IP or hostname.
        user: Administrative SSH user (must not be zero-trust tunnel user).
        key: Path to operator SSH private key.
        url: Optional controller URL for readiness polling.

    Raises:
        typer.Exit: With code 1 if validation, SSH authorization, or restart fails.
    """
    normalized = target.strip().lower()
    if normalized not in _SYSTEMD_UNIT_ALIASES:
        console.print(
            f"[bold red]Invalid service target '{target}'.[/] Choose one of: controller, worker, dashboard."
        )
        raise typer.Exit(code=1)
    if not admin:
        console.print(
            "[bold red]Safety gate:[/] restarting remote systemd services requires --admin."
        )
        raise typer.Exit(code=1)

    target_host, target_user, target_key = _resolve_admin_target(
        profile=profile, host=host, user=user, key=key
    )
    if target_user == "hexaqueue-ci":
        console.print(
            "[bold red]SSH boundary violation:[/] zero-trust tunnel user 'hexaqueue-ci' cannot run host systemd commands."
        )
        raise typer.Exit(code=1)

    unit = _SYSTEMD_UNIT_ALIASES[normalized]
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
    ssh_cmd.extend(
        [f"{target_user}@{target_host}", f"sudo systemctl restart {shlex.quote(unit)}"]
    )

    proc = subprocess.run(ssh_cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        console.print(
            f"[bold red]Failed to restart {unit}:[/] {proc.stderr.strip() or f'exit {proc.returncode}'}"
        )
        raise typer.Exit(code=proc.returncode or 1)

    console.print(f"[green]Restarted {unit} on {target_user}@{target_host}.[/]")
    if wait and normalized == "controller":
        server_url, _ = _resolve_cluster_endpoint(profile, url)
        ok, _, elapsed_ms = _poll_health(
            f"{server_url.rstrip('/')}/health/ready", timeout_seconds=15.0
        )
        if not ok:
            console.print(
                f"[bold red]✖ {unit} restarted, but /health/ready did not recover in time.[/]"
            )
            raise typer.Exit(code=1)
        console.print(f"[green]Controller ready ({elapsed_ms:.2f} ms).[/]")


@app.command("metrics")
def metrics_cmd(
    window: str = typer.Option(
        "24h",
        "--window",
        "-w",
        help="Aggregation window: 1h, 24h, 7d, or 30d",
    ),
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    profile: str | None = typer.Option(
        None,
        "--profile",
        "-p",
        help="Cluster profile from ~/.config/hexaqueue/clusters.toml",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_API_TOKEN",
        help="Optional bearer token",
    ),
    admin_token: str | None = typer.Option(
        None,
        "--admin-token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Optional administrative elevation token for cluster-wide worker stats",
    ),
    output_json: bool = typer.Option(
        False,
        "--json",
        help="Emit raw JSON payload",
    ),
) -> None:
    """Display job and worker lifecycle flow metrics from `/v1/metrics/flow`."""
    if window not in {"1h", "24h", "7d", "30d"}:
        console.print(
            f"[bold red]Invalid window {window!r}.[/] Expected one of: 1h, 24h, 7d, 30d."
        )
        raise typer.Exit(code=2)
    server_url, _ = _resolve_cluster_endpoint(profile, url)
    path = f"/v1/metrics/flow?window={window}"
    if admin_token:
        path = f"{path}&elevate=true"
    try:
        data = _cluster_api_request(
            "GET", server_url, path, token=token, admin_token=admin_token
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to fetch flow metrics:[/] {exc}")
        raise typer.Exit(code=1) from exc

    if output_json:
        console.print_json(json.dumps(data))
        return

    pending = data.get("pending_latency", {})
    running = data.get("running_latency", {})
    terminal = data.get("terminal", {})
    table = Table(
        title=f"Flow Metrics ({data.get('window', window)}, scope={data.get('scope', 'user')})"
    )
    table.add_column("Metric", style="cyan")
    table.add_column("Count", justify="right")
    table.add_column("Min (s)", justify="right")
    table.add_column("Mean (s)", justify="right")
    table.add_column("p50 (s)", justify="right")
    table.add_column("p95 (s)", justify="right")
    table.add_column("p99 (s)", justify="right")
    table.add_column("Max (s)", justify="right")
    for label, stats in (("Pending", pending), ("Running", running)):
        table.add_row(
            label,
            str(stats.get("count", 0)),
            f"{stats.get('min_s', 0.0):.2f}",
            f"{stats.get('mean_s', 0.0):.2f}",
            f"{stats.get('p50_s', 0.0):.2f}",
            f"{stats.get('p95_s', 0.0):.2f}",
            f"{stats.get('p99_s', 0.0):.2f}",
            f"{stats.get('max_s', 0.0):.2f}",
        )
    console.print(table)
    console.print(
        "Terminal: "
        f"total={terminal.get('total', 0)} "
        f"completed={terminal.get('completed', 0)} "
        f"failed={terminal.get('failed', 0)} "
        f"cancelled={terminal.get('cancelled', 0)} "
        f"timed_out={terminal.get('timed_out', 0)} "
        f"preempted={terminal.get('preempted', 0)}"
    )
    workers = data.get("workers", [])
    if workers:
        wtable = Table(title="Worker Lifetimes")
        wtable.add_column("Worker", style="green")
        wtable.add_column("Jobs", justify="right")
        wtable.add_column("Lifetime (s)", justify="right")
        wtable.add_column("Busy (s)", justify="right")
        wtable.add_column("Idle (s)", justify="right")
        wtable.add_column("Idle %", justify="right")
        for w in workers:
            wtable.add_row(
                str(w.get("worker_id", "")),
                str(w.get("jobs_executed", 0)),
                f"{w.get('lifetime_s', 0.0):.1f}",
                f"{w.get('busy_s', 0.0):.1f}",
                f"{w.get('idle_s', 0.0):.1f}",
                f"{w.get('idle_pct', 0.0):.1f}%",
            )
        console.print(wtable)


def _parse_since_option(since: str | None) -> str | None:
    """Convert relative shorthand (e.g. 15m, 1h, 2d) or ISO timestamp to ISO 8601 UTC."""
    if not since:
        return None
    raw = since.strip()
    if not raw:
        return None
    unit_seconds = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    suffix = raw[-1].lower()
    if suffix in unit_seconds and raw[:-1].isdigit():
        delta = timedelta(seconds=int(raw[:-1]) * unit_seconds[suffix])
        return (datetime.now(UTC) - delta).isoformat()
    return raw


@app.command("logs")
def logs_cmd(
    url: str = typer.Option(
        "http://127.0.0.1:8000",
        "--url",
        envvar="HEXAQUEUE_SERVER_URL",
        help="Hexaqueue controller base URL",
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        envvar="HEXAQUEUE_ADMIN_TOKEN",
        help="Bearer auth token",
    ),
    node: str | None = typer.Option(
        None,
        "--node",
        help="Filter by worker node ID or hostname",
    ),
    source: str = typer.Option(
        "all",
        "--source",
        help="Log source filter: all, worker_journal, or flow_log",
    ),
    ip: str | None = typer.Option(
        None,
        "--ip",
        help="Filter by source/destination IP address",
    ),
    text: str | None = typer.Option(
        None,
        "--text",
        help="Plain-text substring filter",
    ),
    since: str | None = typer.Option(
        None,
        "--since",
        help="Start time (relative like 15m, 1h, 2d or ISO 8601 UTC timestamp)",
    ),
    limit: int = typer.Option(
        100,
        "--limit",
        min=1,
        max=1000,
        help="Maximum number of log entries to return",
    ),
    format_str: str = format_option(),
) -> None:
    """Query read-only infrastructure logs (worker journald & subnet flow logs).

    Notes/Architectural Intent:
        Delegates to GET /v1/cluster/infra-logs on the controller so operators
        can inspect post-termination worker logs without direct cloud read IAM.
    """
    fmt = resolve_format(format_str)
    params: dict[str, Any] = {"source": source, "limit": limit}
    if node:
        params["node_id"] = node
    if ip:
        params["ip_address"] = ip
    if text:
        params["text"] = text
    resolved_since = _parse_since_option(since)
    if resolved_since:
        params["since"] = resolved_since

    query_string = urllib.parse.urlencode(params)
    data = _cluster_api_request(
        "GET",
        url,
        f"/v1/cluster/infra-logs?{query_string}",
        token=token,
        timeout=15.0,
    )
    if fmt == "json":
        typer.echo(json.dumps(data, indent=2))
        return

    enabled = bool(data.get("enabled", False))
    provider = str(data.get("provider", "none"))
    status_msg = str(data.get("status_message", ""))
    entries = data.get("entries", [])
    if not enabled:
        console.print(
            Panel(
                status_msg or "Infrastructure log search is disabled.",
                title=f"Infra Logs ({provider})",
                border_style="yellow",
            )
        )
        return
    if not entries:
        console.print(f"[dim]No infrastructure log entries found ({provider}).[/dim]")
        return

    table = Table(title=f"Infrastructure Logs ({provider})")
    table.add_column("Timestamp", style="cyan", no_wrap=True)
    table.add_column("Source", style="magenta", no_wrap=True)
    table.add_column("Node / IP", style="green")
    table.add_column("Level", style="yellow", no_wrap=True)
    table.add_column("Message")
    for entry in entries:
        node_or_ip = str(entry.get("node_id") or entry.get("ip_address") or "-")
        table.add_row(
            str(entry.get("timestamp", "")),
            str(entry.get("source", "")),
            node_or_ip,
            str(entry.get("level") or "-"),
            str(entry.get("message", "")),
        )
    console.print(table)
