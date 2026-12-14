"""Modular CQRS ``@presenter`` adapters and ``PresenterRegistry`` factory for ``hq`` CLI.

Notes/Architectural Intent:
    Bridges ``hexastack_cqrs`` declarative ``@presenter(ResponseDTO, output_format)``
    dispatch and ``PresenterRegistry`` with Hexaqueue's Rich/table/JSON/Markdown/plain
    terminal renderers. All generated presenter classes carry ``PresenterMetadata`` so
    ``autodiscover_cqrs(["hexaqueue_cli.adapters.presenters"], pipeline)`` discovers and
    registers them automatically.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from hexastack_core.domain import Generic
from hexastack_core.ports import PresenterPort
from hexastack_cqrs.infra.decorators import presenter
from hexastack_cqrs.infra.registries.presenter import PresenterRegistry
from rich.console import Console

from hexaqueue_cli.adapters.presenter import CliPresenter
from hexaqueue_cli.domain.models import (
    BastionSessionListReport,
    ClusterStatsReport,
    ClusterTopReport,
    CollateralListReport,
    JobListReport,
    NodesListReport,
    RunListReport,
    WorkflowStateReport,
)
from hexaqueue_core.domain.collateral import CollateralBundle
from hexaqueue_core.domain.explainability import (
    FairShareTreeReport,
    SchedulingDecisionReport,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_server.domain.models import RunStatusReport

SUPPORTED_FORMATS: tuple[str, ...] = ("table", "rich", "json", "markdown", "plain")


class _DelegatedDtoPresenter(PresenterPort):
    """Base ``PresenterPort`` delegating rendering to ``CliPresenter``."""

    _render_fn: Callable[[CliPresenter, Any, str], None]
    _output_format: str

    def __init__(self, console: Console | None = None) -> None:
        self._cli_presenter = CliPresenter(console=console)

    def present(self, instance: Generic) -> Any | None:
        """Render ``instance`` in the bound output format."""
        self._render_fn(self._cli_presenter, instance, self._output_format)
        return None


_PRESENTER_SPECS: tuple[
    tuple[type[Generic], Callable[[CliPresenter, Any, str], None], tuple[str, ...]], ...
] = (
    (
        RunStatusReport,
        lambda p, dto, fmt: p.render_run_status(dto, fmt),
        SUPPORTED_FORMATS,
    ),
    (
        RunListReport,
        lambda p, dto, fmt: p.render_runs_table(dto.runs, fmt),
        SUPPORTED_FORMATS,
    ),
    (
        JobSpec,
        lambda p, dto, fmt: p.render_job(dto, fmt),
        SUPPORTED_FORMATS,
    ),
    (
        JobListReport,
        lambda p, dto, fmt: p.render_jobs_table(dto.jobs, fmt),
        SUPPORTED_FORMATS,
    ),
    (
        CollateralBundle,
        lambda p, dto, fmt: p.render_collateral_detail(dto, fmt),
        SUPPORTED_FORMATS,
    ),
    (
        CollateralListReport,
        lambda p, dto, fmt: p.render_collateral_list(dto.bundles, fmt),
        SUPPORTED_FORMATS,
    ),
    (
        ClusterStatsReport,
        lambda p, dto, fmt: p.render_cluster_stats(dto, fmt),
        SUPPORTED_FORMATS,
    ),
    (
        NodesListReport,
        lambda p, dto, fmt: p.render_nodes_table(dto.nodes, fmt),
        SUPPORTED_FORMATS,
    ),
    (
        FairShareTreeReport,
        lambda p, dto, fmt: p.render_fairshare_tree(dto, fmt),
        SUPPORTED_FORMATS,
    ),
    (
        SchedulingDecisionReport,
        lambda p, dto, fmt: (
            p.render_why_summary(dto)
            if fmt == "why"
            else p.render_explain_report(dto, fmt)
        ),
        (*SUPPORTED_FORMATS, "why"),
    ),
    (
        BastionSessionListReport,
        lambda p, dto, fmt: p.render_bastion_sessions_table(dto.sessions, fmt),
        SUPPORTED_FORMATS,
    ),
    (
        ClusterTopReport,
        lambda p, dto, _fmt: p.render_top_dashboard(dto.stats, dto.nodes, dto.jobs),
        SUPPORTED_FORMATS,
    ),
    (
        WorkflowStateReport,
        lambda p, dto, fmt: p.render_workflow_state(
            dto.state, dto.checkpoints, format_type=fmt
        ),
        SUPPORTED_FORMATS,
    ),
)

_GENERATED_PRESENTER_CLASSES: list[
    tuple[type[Generic], str, type[_DelegatedDtoPresenter]]
] = []


def _build_presenter_classes() -> None:
    """Generate and decorate ``@presenter`` classes for all registered DTO/format pairs."""
    for dto_cls, render_fn, formats in _PRESENTER_SPECS:
        for fmt in formats:
            cls_name = f"{dto_cls.__name__}{fmt.capitalize()}Presenter"
            cls: type[_DelegatedDtoPresenter] = type(
                cls_name,
                (_DelegatedDtoPresenter,),
                {
                    "_render_fn": staticmethod(render_fn),
                    "_output_format": fmt,
                    "__doc__": f"Presenter for ``{dto_cls.__name__}`` in ``{fmt}`` format.",
                },
            )
            decorated = presenter(dto_cls, fmt)(cls)
            globals()[cls_name] = decorated
            _GENERATED_PRESENTER_CLASSES.append((dto_cls, fmt, decorated))


_build_presenter_classes()


def create_hexaqueue_presenter_registry(
    console: Console | None = None,
) -> PresenterRegistry:
    """Create a ``PresenterRegistry`` populated with all Hexaqueue ``@presenter`` adapters.

    Args:
        console: Optional Rich ``Console`` passed to each presenter adapter.

    Returns:
        Populated ``PresenterRegistry`` ready for ``ExecutionPipeline`` or CLI dispatch.

    Notes/Architectural Intent:
        Supports both ``autodiscover_cqrs`` zero-arg construction and explicit
        console injection for deterministic unit testing.
    """
    registry = PresenterRegistry()
    for dto_cls, fmt, cls in _GENERATED_PRESENTER_CLASSES:
        registry.register(dto_cls, fmt, cls(console=console))
    return registry


def present_dto(
    dto: Generic,
    output_format: str = "table",
    *,
    console: Console | None = None,
) -> Any | None:
    """Present a ``Generic`` response DTO using ``PresenterRegistry``.

    Args:
        dto: ``Generic`` response model instance to render.
        output_format: Target format (``table``, ``rich``, ``json``, ``markdown``, ``plain``, ``why``).
        console: Optional Rich ``Console`` override.

    Returns:
        Presenter return value (``None`` for console-printing presenters).

    Raises:
        PresenterRegistryError: If no presenter is registered for ``(type(dto), output_format)``.

    Notes/Architectural Intent:
        Single CLI presentation entrypoint replacing imperative ``CliPresenter.render_*``
        dispatch across ``main.py`` and ``commands/*``.
    """
    registry = create_hexaqueue_presenter_registry(console=console)
    return registry.present(dto, output_format)


__all__ = [
    "create_hexaqueue_presenter_registry",
    "present_dto",
    "SUPPORTED_FORMATS",
]
