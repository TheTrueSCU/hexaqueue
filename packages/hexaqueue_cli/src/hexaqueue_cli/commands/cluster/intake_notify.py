"""Cluster intake and notification settings CLI subcommands."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import typer
from rich.table import Table

from hexaqueue_cli.commands.cluster.app import app, console
from hexaqueue_cli.infra.options import format_option, resolve_format
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationOwnershipScope,
)

intake_app = typer.Typer(
    name="intake",
    help="Pause, resume, or inspect cluster job intake state",
    no_args_is_help=True,
)
app.add_typer(intake_app, name="intake")

notify_app = typer.Typer(
    name="notify",
    help="Inspect, configure, and test Apprise cluster notification routing",
    no_args_is_help=True,
)
app.add_typer(notify_app, name="notify")


def _cluster_api_request(
    method: str,
    url: str,
    path: str,
    *,
    token: str | None = None,
    admin_token: str | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Perform an authenticated JSON HTTP request against the Hexaqueue server."""
    target = f"{url.rstrip('/')}{path}"
    if not target.startswith(("http://", "https://")):
        raise ValueError(f"Unsupported cluster URL scheme: {target}")
    headers: dict[str, str] = {"User-Agent": "hexaqueue-cli"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if admin_token:
        headers["X-Hexaqueue-Admin-Token"] = admin_token
    data: bytes | None = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(  # noqa: S310
        target, data=data, headers=headers, method=method
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return json.loads(resp.read().decode("utf-8"))


@intake_app.command("status")
def intake_status_cmd(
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
    format_str: str = format_option(),
) -> None:
    """Display current cluster job intake readiness and pause reason."""
    fmt = resolve_format(format_str)
    try:
        snapshot = _cluster_api_request("GET", url, "/v1/cluster/scaling", token=token)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to query cluster intake status:[/] {exc}")
        raise typer.Exit(code=1) from None
    accepting = bool(snapshot.get("accepting_jobs", True))
    reason = snapshot.get("intake_pause_reason")
    result = {
        "accepting_jobs": accepting,
        "intake_pause_reason": reason,
        "scaling_status": snapshot.get("scaling_status", "IDLE"),
    }
    if fmt == "json":
        typer.echo(json.dumps(result, indent=2))
        return
    badge = (
        "[green]ACCEPTING JOBS[/]" if accepting else "[yellow]NOT ACCEPTING NEW JOBS[/]"
    )
    console.print(f"Cluster Intake: {badge}")
    if reason:
        console.print(f"Reason: {reason}")


@intake_app.command("pause")
def intake_pause_cmd(
    reason: str | None = typer.Option(
        None,
        "--reason",
        "-r",
        help="Optional maintenance or fallback reason",
    ),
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
        help="Operator/admin bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Pause cluster job intake (GET /health/ready returns 503 for local-runner fallback)."""
    fmt = resolve_format(format_str)
    try:
        snapshot = _cluster_api_request(
            "POST",
            url,
            "/v1/cluster/intake",
            token=token,
            payload={"accepting_jobs": False, "reason": reason},
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to pause cluster intake:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(snapshot, indent=2))
        return
    console.print("[yellow]Cluster intake paused (NOT ACCEPTING NEW JOBS).[/]")
    if snapshot.get("intake_pause_reason"):
        console.print(f"Reason: {snapshot['intake_pause_reason']}")


@intake_app.command("resume")
def intake_resume_cmd(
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
        help="Operator/admin bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Resume cluster job intake so remote runners accept new jobs."""
    fmt = resolve_format(format_str)
    try:
        snapshot = _cluster_api_request(
            "POST",
            url,
            "/v1/cluster/intake",
            token=token,
            payload={"accepting_jobs": True},
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to resume cluster intake:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(snapshot, indent=2))
        return
    console.print("[green]Cluster intake resumed (ACCEPTING JOBS).[/]")


@notify_app.command("status")
def notify_status_cmd(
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
    format_str: str = format_option(),
) -> None:
    """Display active Apprise notification routing settings (secrets masked)."""
    fmt = resolve_format(format_str)
    try:
        settings = _cluster_api_request(
            "GET", url, "/v1/cluster/notifications/settings", token=token
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to fetch notification settings:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(settings, indent=2))
        return
    table = Table(title="Cluster Notification Routing", show_lines=True)
    table.add_column("Category", style="cyan")
    table.add_column("Targets (Masked)")
    for cat in ("ops_critical", "ops_info", "budget", "runs_default"):
        urls = settings.get(cat) or []
        table.add_row(cat, ", ".join(urls) if urls else "[dim]none[/]")
    table.add_row("cooldown_seconds", str(settings.get("cooldown_seconds", 300.0)))
    table.add_row("run_triggers", str(settings.get("run_triggers", "ERRORS")))
    table.add_row("job_triggers", str(settings.get("job_triggers", "NONE")))
    table.add_row("ops_info_enabled", str(settings.get("ops_info_enabled", True)))
    console.print(table)


@notify_app.command("set")
def notify_set_cmd(
    ops_critical: str | None = typer.Option(
        None, "--ops-critical", help="Comma-separated Apprise URLs for ops_critical"
    ),
    ops_info: str | None = typer.Option(
        None, "--ops-info", help="Comma-separated Apprise URLs for ops_info"
    ),
    budget: str | None = typer.Option(
        None, "--budget", help="Comma-separated Apprise URLs for budget"
    ),
    runs_default: str | None = typer.Option(
        None, "--runs-default", help="Comma-separated Apprise URLs for runs_default"
    ),
    cooldown: float = typer.Option(
        300.0, "--cooldown", help="Deduplication cooldown in seconds"
    ),
    run_triggers: str = typer.Option(
        "ERRORS",
        "--run-triggers",
        help="Default run triggers (e.g. ERRORS, TERMINAL, COMPLETED,FAILED)",
    ),
    job_triggers: str = typer.Option(
        "NONE",
        "--job-triggers",
        help="Default job triggers (e.g. NONE, ERRORS, TERMINAL)",
    ),
    ops_info_enabled: bool = typer.Option(
        True,
        "--ops-info-enabled/--no-ops-info-enabled",
        help="Enable or disable informational ops_info alerts",
    ),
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
        help="Operator/admin bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Update and persist category-routed Apprise notification settings."""
    fmt = resolve_format(format_str)

    def _split(raw: str | None) -> list[str]:
        return [p.strip() for p in raw.split(",") if p.strip()] if raw else []

    payload = {
        "ops_critical": _split(ops_critical),
        "ops_info": _split(ops_info),
        "budget": _split(budget),
        "runs_default": _split(runs_default),
        "cooldown_seconds": cooldown,
        "run_triggers": run_triggers,
        "job_triggers": job_triggers,
        "ops_info_enabled": ops_info_enabled,
    }
    try:
        updated = _cluster_api_request(
            "PUT",
            url,
            "/v1/cluster/notifications/settings",
            token=token,
            payload=payload,
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to update notification settings:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(updated, indent=2))
        return
    console.print("[green]Cluster notification routing updated.[/]")


@notify_app.command("test")
def notify_test_cmd(
    category: NotificationAlertCategory = typer.Option(
        NotificationAlertCategory.OPS_CRITICAL,
        "--category",
        help="Target routing category to test",
    ),
    message: str | None = typer.Option(
        None, "--message", help="Optional custom test message body"
    ),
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
        help="Operator/admin bearer auth token",
    ),
    format_str: str = format_option(),
) -> None:
    """Send a synthetic test alert to configured Apprise channels."""
    fmt = resolve_format(format_str)
    try:
        res = _cluster_api_request(
            "POST",
            url,
            "/v1/cluster/notifications/test",
            token=token,
            payload={"category": category.value, "message": message},
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to send test notification:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(res, indent=2))
        return
    if res.get("delivered"):
        console.print(
            f"[green]Test alert delivered to {res.get('target_count', 0)} target(s) in '{category.value}'.[/]"
        )
    else:
        console.print(
            f"[yellow]Test alert not delivered (targets={res.get('target_count', 0)}).[/]"
        )


@notify_app.command("prefs-show")
def notify_prefs_show_cmd(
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
    format_str: str = format_option(),
) -> None:
    """Display personal notification filter preferences (secrets masked)."""
    fmt = resolve_format(format_str)
    try:
        prefs = _cluster_api_request(
            "GET", url, "/v1/cluster/notifications/preferences", token=token
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to fetch notification preferences:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(prefs, indent=2))
        return
    table = Table(title="Personal Notification Preferences", show_lines=True)
    table.add_column("Setting", style="cyan")
    table.add_column("Value")
    for key in (
        "user_id",
        "enabled",
        "run_triggers",
        "job_triggers",
        "ownership_scope",
        "project_ids",
        "owner_ids",
        "targets",
    ):
        val = prefs.get(key)
        table.add_row(key, ", ".join(val) if isinstance(val, list) else str(val))
    console.print(table)


@notify_app.command("prefs-set")
def notify_prefs_set_cmd(
    enabled: bool = typer.Option(
        True, "--enabled/--disabled", help="Enable or disable personal alerts"
    ),
    targets: str | None = typer.Option(
        None, "--targets", help="Comma-separated personal Apprise URLs"
    ),
    run_triggers: str = typer.Option(
        "TERMINAL",
        "--run-triggers",
        help="Run trigger filter (e.g. TERMINAL, ERRORS, COMPLETED,FAILED, NONE)",
    ),
    job_triggers: str = typer.Option(
        "NONE",
        "--job-triggers",
        help="Job trigger filter (e.g. NONE, FAILED,PREEMPTED, ERRORS, TERMINAL)",
    ),
    scope: NotificationOwnershipScope = typer.Option(
        NotificationOwnershipScope.MINE,
        "--scope",
        help="Ownership scope (mine, project, all)",
    ),
    projects: str | None = typer.Option(
        None, "--projects", help="Comma-separated project IDs for project scope"
    ),
    owners: str | None = typer.Option(
        None, "--owners", help="Comma-separated explicit owner IDs to follow"
    ),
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
    format_str: str = format_option(),
) -> None:
    """Update and persist personal notification filter preferences."""
    fmt = resolve_format(format_str)

    def _split(raw: str | None) -> list[str]:
        return [p.strip() for p in raw.split(",") if p.strip()] if raw else []

    payload = {
        "enabled": enabled,
        "targets": _split(targets),
        "run_triggers": run_triggers,
        "job_triggers": job_triggers,
        "ownership_scope": scope.value,
        "project_ids": _split(projects),
        "owner_ids": _split(owners),
    }
    try:
        updated = _cluster_api_request(
            "PUT",
            url,
            "/v1/cluster/notifications/preferences",
            token=token,
            payload=payload,
        )
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Failed to update notification preferences:[/] {exc}")
        raise typer.Exit(code=1) from None
    if fmt == "json":
        typer.echo(json.dumps(updated, indent=2))
        return
    console.print("[green]Personal notification preferences updated.[/]")
