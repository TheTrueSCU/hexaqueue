"""REST endpoint for job and worker lifecycle flow metrics (#213).

Notes/Architectural Intent:
    Exposes ``GET /v1/metrics/flow`` with strict RBAC scoping: standard users
    receive metrics computed only over their own jobs with cluster worker
    lifetimes withheld, while elevated operators receive cluster-wide metrics
    and per-worker lifetime/idle accounting.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from hexastack_core.ports.container import ContainerPort

from hexaqueue_core.domain.flow_metrics import (
    FlowMetricsReport,
    FlowMetricsWindow,
    build_flow_metrics_report,
)
from hexaqueue_server.adapters.api.auth import get_auth_context
from hexaqueue_server.ports.controller import SchedulerControllerPort


def _resolve_controller(request: Request) -> SchedulerControllerPort:
    """Resolve SchedulerControllerPort from application DI container."""
    di: ContainerPort | None = getattr(request.app.state, "container", None)
    if di is None or SchedulerControllerPort not in di:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="SchedulerControllerPort is not configured on this server.",
        )
    return di.resolve(SchedulerControllerPort)


def create_metrics_router() -> APIRouter:
    """Construct APIRouter exposing ``/metrics/flow``."""
    router = APIRouter(tags=["Metrics"])

    @router.get(
        "/metrics/flow",
        response_model=FlowMetricsReport,
        summary="Retrieve job and worker lifecycle flow metrics across a time window",
    )
    async def get_flow_metrics(
        request: Request,
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
        window: Annotated[
            FlowMetricsWindow,
            Query(description="Time window: 1h, 24h, 7d, or 30d"),
        ] = FlowMetricsWindow.TWENTY_FOUR_HOURS,
    ) -> FlowMetricsReport:
        user_id, is_elevated = auth
        controller = _resolve_controller(request)
        all_jobs = await controller.list_jobs()
        if is_elevated:
            scoped_jobs = all_jobs
            scope = "cluster"
            include_workers = True
        else:
            scoped_jobs = [
                job for job in all_jobs if job.user == user_id or job.owner == user_id
            ]
            scope = "user"
            include_workers = False
        return build_flow_metrics_report(
            scoped_jobs,
            window=window,
            scope=scope,
            include_workers=include_workers,
        )

    return router


__all__ = [
    "create_metrics_router",
]
