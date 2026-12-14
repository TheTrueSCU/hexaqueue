"""Domain models for CLI cluster monitoring, collections, and composite reports.

Notes/Architectural Intent:
    Defines typed ``hexastack_core.domain.Generic`` response envelopes for
    collection and composite CLI views so ``PresenterRegistry`` and ``@presenter``
    adapters can dispatch unambiguously on ``(type(result), output_format)``.
"""

from typing import Any

from hexastack_core.domain import Generic
from pydantic import ConfigDict, Field

from hexaqueue_core.domain.bastion import BastionSession
from hexaqueue_core.domain.collateral import CollateralBundle
from hexaqueue_core.domain.cqrs import ClusterStatsReport
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
from hexaqueue_server.domain.models import RunStatusReport


class RunListReport(Generic):
    """Typed collection envelope for ``hq run list`` presentation.

    Notes/Architectural Intent:
        Wraps ``list[RunStatusReport]`` in a ``Generic`` DTO for ``PresenterRegistry`` dispatch.
    """

    model_config = ConfigDict(frozen=True)
    runs: list[RunStatusReport] = Field(
        default_factory=list, description="Run status snapshots"
    )


class JobListReport(Generic):
    """Typed collection envelope for ``hq jobs`` / ``hq list`` presentation.

    Notes/Architectural Intent:
        Wraps ``list[JobSpec]`` in a ``Generic`` DTO for ``PresenterRegistry`` dispatch.
    """

    model_config = ConfigDict(frozen=True)
    jobs: list[JobSpec] = Field(default_factory=list, description="Job specifications")


class CollateralListReport(Generic):
    """Typed collection envelope for ``hq collateral list`` presentation.

    Notes/Architectural Intent:
        Wraps ``list[CollateralBundle]`` in a ``Generic`` DTO for ``PresenterRegistry`` dispatch.
    """

    model_config = ConfigDict(frozen=True)
    bundles: list[CollateralBundle] = Field(
        default_factory=list, description="Collateral bundle records"
    )


class NodesListReport(Generic):
    """Typed collection envelope for ``hq nodes`` / ``hq node list`` presentation.

    Notes/Architectural Intent:
        Wraps ``list[NodeTelemetryPulse]`` in a ``Generic`` DTO for ``PresenterRegistry`` dispatch.
    """

    model_config = ConfigDict(frozen=True)
    nodes: list[NodeTelemetryPulse] = Field(
        default_factory=list, description="Worker node telemetry pulses"
    )


class BastionSessionListReport(Generic):
    """Typed collection envelope for ``hq admin session list`` presentation.

    Notes/Architectural Intent:
        Wraps ``list[BastionSession]`` in a ``Generic`` DTO for ``PresenterRegistry`` dispatch.
    """

    model_config = ConfigDict(frozen=True)
    sessions: list[BastionSession] = Field(
        default_factory=list, description="Active bastion session records"
    )


class ClusterTopReport(Generic):
    """Typed composite envelope for ``hq top`` dashboard presentation.

    Notes/Architectural Intent:
        Combines cluster stats, node telemetry, and jobs into a single ``Generic`` DTO.
    """

    model_config = ConfigDict(frozen=True)
    stats: ClusterStatsReport = Field(description="Aggregate cluster statistics")
    nodes: list[NodeTelemetryPulse] = Field(
        default_factory=list, description="Active worker node telemetry pulses"
    )
    jobs: list[JobSpec] = Field(
        default_factory=list, description="Active or recent jobs"
    )


class WorkflowStateReport(Generic):
    """Typed composite envelope for ``hq workflow status`` presentation.

    Notes/Architectural Intent:
        Wraps workflow state dict and checkpoints into a ``Generic`` DTO.
    """

    model_config = ConfigDict(frozen=True)
    state: Any = Field(description="Workflow execution state")
    checkpoints: list[Any] = Field(
        default_factory=list, description="Workflow step checkpoints"
    )


__all__ = [
    "BastionSessionListReport",
    "ClusterStatsReport",
    "ClusterTopReport",
    "CollateralListReport",
    "JobListReport",
    "NodesListReport",
    "RunListReport",
    "WorkflowStateReport",
]
