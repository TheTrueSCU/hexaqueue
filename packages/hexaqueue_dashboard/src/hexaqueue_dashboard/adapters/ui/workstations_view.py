"""Role-scoped workstation visibility, join-parameter summary, and self-service controls.

Notes/Architectural Intent:
    Surfaces effective ``hq node join`` parameters and Pause/Resume/Leave
    controls inside the Dashboard without requiring ``cluster.topology.read``:
    - ``user``: own ``PERSONAL``-tier nodes + pause/resume/leave.
    - ``team_lead``: adds their team(s)' ``TEAM``-tier nodes.
    - ``admin``: all tiers (``PERSONAL``, ``TEAM``, ``SHARED``).
    Attaching a new node (``hq node join``) intentionally remains CLI-only.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from hexaqueue_core.domain.rbac import AuthzContext
from hexaqueue_core.domain.telemetry import NodeTelemetryPulse


@dataclass(frozen=True)
class WorkstationSummaryRow:
    """View model representing a single role-visible workstation node."""

    worker_id: str
    trust_tier: str
    owner_id: str | None
    team_id: str | None
    active_jobs: int
    memory_total_mb: int
    join_parameters: dict[str, str]
    can_manage: bool


def _normalized_tier(node: NodeTelemetryPulse) -> str:
    """Return normalized uppercase trust tier for ``node``."""
    return (node.trust_tier or "SHARED").strip().upper()


def filter_visible_workstations(
    nodes: Sequence[NodeTelemetryPulse],
    authz_ctx: AuthzContext,
    *,
    include_shared: bool = True,
) -> list[NodeTelemetryPulse]:
    """Return nodes visible to ``authz_ctx`` based on trust-tier RBAC scope.

    Args:
        nodes: All currently registered cluster node telemetry pulses.
        authz_ctx: Compiled ``AuthzContext`` for the active Dashboard user.
        include_shared: When ``False``, excludes ``SHARED`` cluster infrastructure
            nodes even for elevated/admin callers (e.g. Profile modal).

    Returns:
        Filtered list of ``NodeTelemetryPulse`` records sorted by ``worker_id``.
    """
    if authz_ctx.is_elevated:
        candidates = (
            nodes
            if include_shared
            else [n for n in nodes if _normalized_tier(n) != "SHARED"]
        )
        return sorted(candidates, key=lambda n: n.worker_id)

    visible: list[NodeTelemetryPulse] = []
    for node in nodes:
        tier = _normalized_tier(node)
        is_own_personal = tier == "PERSONAL" and node.owner_id == authz_ctx.principal_id
        is_led_team = (
            tier == "TEAM"
            and bool(node.team_id)
            and node.team_id in authz_ctx.lead_team_ids
        )
        if is_own_personal or is_led_team:
            visible.append(node)
    return sorted(visible, key=lambda n: n.worker_id)


def format_join_parameters(node: NodeTelemetryPulse) -> dict[str, str]:
    """Extract effective ``hq node join`` parameters for dispatch diagnostics.

    Args:
        node: Target worker telemetry pulse.

    Returns:
        Ordered mapping of human-readable parameter names to string values.
    """
    params: dict[str, str] = {"tier": _normalized_tier(node)}
    if node.owner_id:
        params["owner"] = node.owner_id
    if node.team_id:
        params["team"] = node.team_id
    params["memory_mb"] = str(node.memory_total_mb)
    for key in sorted(node.labels):
        value = str(node.labels[key]).strip()
        if value:
            params[key] = value
    return params


def build_workstation_rows(
    nodes: Sequence[NodeTelemetryPulse],
    authz_ctx: AuthzContext,
    *,
    include_shared: bool = True,
) -> list[WorkstationSummaryRow]:
    """Compile role-filtered ``WorkstationSummaryRow`` view models.

    Args:
        nodes: Cluster node telemetry pulses.
        authz_ctx: Compiled ``AuthzContext`` for the active Dashboard user.
        include_shared: When ``False``, excludes ``SHARED`` cluster infrastructure
            nodes even for elevated/admin callers.

    Returns:
        List of ``WorkstationSummaryRow`` entries sorted by ``worker_id``.
    """
    rows: list[WorkstationSummaryRow] = []
    for node in filter_visible_workstations(
        nodes, authz_ctx, include_shared=include_shared
    ):
        tier = _normalized_tier(node)
        can_manage = authz_ctx.is_elevated or (
            tier == "PERSONAL" and node.owner_id == authz_ctx.principal_id
        )
        rows.append(
            WorkstationSummaryRow(
                worker_id=node.worker_id,
                trust_tier=tier,
                owner_id=node.owner_id,
                team_id=node.team_id,
                active_jobs=node.active_jobs,
                memory_total_mb=node.memory_total_mb,
                join_parameters=format_join_parameters(node),
                can_manage=can_manage,
            )
        )
    return rows


def render_my_workstations_section(
    nodes: Sequence[NodeTelemetryPulse],
    authz_ctx: AuthzContext,
    *,
    on_action: Callable[[str, str], Any] | None = None,
    include_shared: bool = False,
) -> None:
    """Render role-scoped workstations with join parameters and Pause/Resume/Leave.

    Args:
        nodes: Current cluster node telemetry pulses.
        authz_ctx: Compiled ``AuthzContext`` for the active Dashboard user.
        on_action: Optional callback invoked as ``on_action(worker_id, action)``
            where ``action`` is ``"pause"``, ``"resume"``, or ``"leave"``.
        include_shared: When ``False`` (default), hides ``SHARED`` cluster
            infrastructure nodes so the Profile modal only lists workstations.

    Notes/Architectural Intent:
        Attaching new systems (``hq node join``) intentionally stays CLI-only.
    """
    from nicegui import ui

    rows = build_workstation_rows(nodes, authz_ctx, include_shared=include_shared)
    ui.label("My Workstations & Join Parameters").classes("text-sm font-semibold")
    if not rows:
        ui.label(
            "No connected workstations visible for your role. "
            "Use 'hq node join' from your terminal to attach a PERSONAL node."
        ).classes("text-xs text-grey-4")
        return

    for row in rows:
        params_summary = " · ".join(f"{k}={v}" for k, v in row.join_parameters.items())
        with ui.card().classes("w-full q-pa-sm bg-grey-9"):
            with ui.row().classes("w-full items-center justify-between gap-2"):
                ui.label(f"{row.worker_id} [{row.trust_tier}]").classes(
                    "text-xs font-semibold"
                )
                ui.label(f"{row.active_jobs} active").classes("text-xs text-grey-4")
            ui.label(params_summary).classes("text-xs font-mono text-grey-4")
            if row.can_manage and on_action is not None:
                with ui.row().classes("w-full justify-end gap-1 mt-1"):
                    for action, label, icon in (
                        ("pause", "Pause", "pause"),
                        ("resume", "Resume", "play_arrow"),
                        ("leave", "Leave", "logout"),
                    ):
                        ui.button(
                            label,
                            icon=icon,
                            on_click=lambda wid=row.worker_id, act=action: on_action(
                                wid, act
                            ),
                        ).props(
                            f'dense flat size="xs" '
                            f'aria-label="{label} workstation {row.worker_id}"'
                        )


__all__ = [
    "build_workstation_rows",
    "filter_visible_workstations",
    "format_join_parameters",
    "render_my_workstations_section",
    "WorkstationSummaryRow",
]
