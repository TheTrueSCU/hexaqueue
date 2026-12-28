"""CLI subcommands for explicit node cordon/uncordon/drain/quarantine controls (#234).

Notes/Architectural Intent:
    Provides CLI parity with the REST routes added in ``hexaqueue_server``
    (``/v1/nodes/{node_id}/{cordon,uncordon,drain,quarantine,control-state}``).
    All mutating commands fail closed unless ``--admin`` is passed explicitly.
"""

from __future__ import annotations

from typing import Any

import httpx
import typer
from rich.console import Console

from hexaqueue_cli.domain.session import resolve_active_context
from hexaqueue_cli.infra.options import url_option

__all__ = [
    "register_node_control_commands",
]

console = Console()


def _resolve_controller_request(
    *,
    context: str | None,
    url: str | None,
    admin: bool,
) -> tuple[str, dict[str, str]]:
    """Resolve controller base URL and auth headers from active CLI context."""
    active_ctx = resolve_active_context(context)
    resolved_url = (
        url.rstrip("/")
        if url
        else (active_ctx.controller_url if active_ctx is not None else None)
    )
    if not resolved_url:
        console.print(
            "[bold red]Error:[/] No controller URL resolved. "
            "Run 'hq auth login' or pass --url explicitly."
        )
        raise typer.Exit(code=1)
    headers: dict[str, str] = {}
    if active_ctx is not None and active_ctx.token is not None:
        headers["Authorization"] = f"Bearer {active_ctx.token.get_secret_value()}"
    if active_ctx is not None and active_ctx.user_id:
        headers["X-Hexaqueue-User"] = active_ctx.user_id
    if admin:
        headers["X-Hexaqueue-Elevate"] = "true"
    return resolved_url, headers


def _invoke_node_control(
    *,
    node_id: str,
    action: str,
    method: str,
    context: str | None,
    url: str | None,
    admin: bool,
) -> dict[str, Any]:
    """Call a node control REST endpoint and render consistent errors."""
    base_url, headers = _resolve_controller_request(
        context=context, url=url, admin=admin
    )
    endpoint = f"{base_url}/v1/nodes/{node_id}/{action}"
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.request(method, endpoint, headers=headers)
            resp.raise_for_status()
            return dict(resp.json())
    except httpx.HTTPStatusError as exc:
        console.print(
            f"[bold red]Error {exc.response.status_code}:[/] {exc.response.text}"
        )
        raise typer.Exit(code=1) from exc
    except Exception as exc:
        console.print(f"[bold red]Error calling {endpoint}:[/] {exc}")
        raise typer.Exit(code=1) from exc


def _print_state(payload: dict[str, Any]) -> None:
    """Print node control flags clearly to the console."""
    node_id = payload.get("node_id", "unknown")
    cordoned = payload.get("cordoned", False)
    draining = payload.get("draining", False)
    quarantined = payload.get("quarantined", False)
    console.print(
        f"[bold cyan]{node_id}[/] "
        f"cordoned={cordoned} draining={draining} quarantined={quarantined}"
    )


def register_node_control_commands(app: typer.Typer) -> None:
    """Register ``control-state``, ``cordon``, ``uncordon``, ``drain``, and ``quarantine``.

    Args:
        app: Parent ``hq node`` Typer application.

    Returns:
        None.
    """

    @app.command("control-state")
    def control_state_cmd(
        node_id: str = typer.Argument(..., help="Target worker node ID"),
        context: str | None = typer.Option(
            None, "--context", "-c", help="Named cluster context"
        ),
        url: str | None = url_option(),
    ) -> None:
        """Inspect cordon, drain, and quarantine flags for a worker node."""
        payload = _invoke_node_control(
            node_id=node_id,
            action="control-state",
            method="GET",
            context=context,
            url=url,
            admin=False,
        )
        _print_state(payload)

    def _make_mutating_cmd(action: str, summary: str) -> None:
        @app.command(action, help=summary)
        def _cmd(
            node_id: str = typer.Argument(..., help="Target worker node ID"),
            admin: bool = typer.Option(
                False,
                "--admin",
                help="Assert explicit administrative elevation for node intervention",
            ),
            context: str | None = typer.Option(
                None, "--context", "-c", help="Named cluster context"
            ),
            url: str | None = url_option(),
        ) -> None:
            if not admin:
                console.print(
                    f"[bold red]Permission denied:[/] 'hq node {action}' on '{node_id}' "
                    "requires explicit administrative elevation (--admin)."
                )
                raise typer.Exit(code=1)
            payload = _invoke_node_control(
                node_id=node_id,
                action=action,
                method="POST",
                context=context,
                url=url,
                admin=admin,
            )
            _print_state(payload)

    _make_mutating_cmd(
        "cordon", "Stop scheduling new job leases on a node without killing jobs"
    )
    _make_mutating_cmd(
        "uncordon", "Clear cordon/drain flags so scheduling resumes on a node"
    )
    _make_mutating_cmd(
        "drain", "Stop new leases while allowing in-flight jobs to finish"
    )
    _make_mutating_cmd("quarantine", "Quarantine a node pending operator remediation")
