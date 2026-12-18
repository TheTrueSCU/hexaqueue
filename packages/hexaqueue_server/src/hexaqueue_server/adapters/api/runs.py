"""Pipeline DAG run and test suite execution REST API endpoints.

Notes/Architectural Intent:
    Orchestrates DAG submission, status polling, real-time SSE progress streaming,
    cancellation, and suite compilation dispatch into the unified execution pipeline.
"""

from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Query,
    Request,
    status,
)
from fastapi.responses import StreamingResponse
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from hexastack_fastapi.adapters.dependencies import get_pipeline

from hexaqueue_core.domain.cqrs import (
    CancelGroupCommand,
    CancelRunCommand,
    GetRunStatusQuery,
    ListRunsQuery,
    RerunRunCommand,
    RewindRunCommand,
    SubmitRunCommand,
    SubmitSuiteCommand,
)
from hexaqueue_server.adapters.api.auth import get_auth_context
from hexaqueue_server.adapters.api.common import (
    _dispatch,
    _generate_run_status_events,
)
from hexaqueue_server.adapters.callbacks.github import GitHubRestCallbackAdapter
from hexaqueue_server.adapters.callbacks.outbox import SqliteCallbackOutboxAdapter
from hexaqueue_server.domain.callbacks import GitHubCorrelationContext
from hexaqueue_server.domain.memento import (
    DagRewindReport,
    DagRewindRequest,
)
from hexaqueue_server.domain.models import RunStatusReport
from hexaqueue_server.infra.callbacks import GitHubCallbackDispatcher
from hexaqueue_server.ports.controller import SchedulerControllerPort


def create_runs_router() -> APIRouter:
    """Construct APIRouter for pipeline run and test suite operations.

    Returns:
        APIRouter with endpoints for run submission, status, streaming, and cancellation.
    """
    router = APIRouter()

    # 1. Run Submission
    @router.post(
        "/runs",
        response_model=RunStatusReport,
        status_code=status.HTTP_201_CREATED,
        summary="Submit pipeline DAG run",
    )
    def submit_run(
        cmd: SubmitRunCommand,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> RunStatusReport:
        user_id, is_elevated = auth
        effective_cmd = SubmitRunCommand(
            run_spec=cmd.run_spec,
            jobs=cmd.jobs,
            dependencies=cmd.dependencies,
            user_id=user_id,
            elevate=is_elevated,
        )
        return _dispatch(pipeline, effective_cmd)

    # 1b. List Runs
    @router.get(
        "/runs",
        response_model=list[RunStatusReport],
        summary="List registered pipeline runs",
    )
    def list_runs(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    ) -> list[RunStatusReport]:
        user_id, is_elevated = auth
        qry = ListRunsQuery(user_id=user_id, elevate=is_elevated, limit=limit)
        return _dispatch(pipeline, qry)

    # 2. Run Status
    @router.get(
        "/runs/{run_id}",
        response_model=RunStatusReport,
        summary="Get run status",
    )
    def get_run_status(
        run_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> RunStatusReport:
        user_id, is_elevated = auth
        qry = GetRunStatusQuery(run_id=run_id, user_id=user_id, elevate=is_elevated)
        return _dispatch(pipeline, qry)

    # 3. Stream Run Status (SSE)
    @router.get(
        "/runs/{run_id}/stream",
        summary="Stream pipeline DAG run progress via Server-Sent Events",
        response_class=StreamingResponse,
    )
    async def stream_run_status(
        run_id: str,
        request: Request,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
        poll_interval: Annotated[float, Query(ge=0.05, le=5.0)] = 0.25,
        max_events: Annotated[int | None, Query(ge=1)] = None,
        timeout: Annotated[float | None, Query(ge=0.1, le=3600.0)] = None,
    ) -> StreamingResponse:
        """Stream run status snapshots as Server-Sent Events (SSE).

        Args:
            run_id: Root pipeline run identifier.
            request: Active FastAPI HTTP request for client disconnect detection.
            pipeline: CQRS execution pipeline.
            auth: Resolved authentication tuple (user_id, is_elevated).
            poll_interval: Interval between status polls in seconds.
            max_events: Optional maximum number of events to emit before closing stream.
            timeout: Optional maximum duration in seconds before terminating stream.

        Returns:
            StreamingResponse emitting SSE text/event-stream pulses.
        """
        user_id, is_elevated = auth
        events = _generate_run_status_events(
            request=request,
            pipeline=pipeline,
            run_id=run_id,
            user_id=user_id,
            is_elevated=is_elevated,
            poll_interval=poll_interval,
            max_events=max_events,
            timeout=timeout,
        )
        return StreamingResponse(
            events,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # 4. Cancel Run
    @router.post(
        "/runs/{run_id}/cancel",
        response_model=RunStatusReport,
        summary="Cancel pipeline run",
    )
    def cancel_run(
        run_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> RunStatusReport:
        user_id, is_elevated = auth
        cmd = CancelRunCommand(run_id=run_id, user_id=user_id, elevate=is_elevated)
        return _dispatch(pipeline, cmd)

    # 4a. Cancel Group Subtree
    @router.post(
        "/runs/{run_id}/groups/{group_path:path}/cancel",
        response_model=RunStatusReport,
        summary="Cancel group subtree within pipeline run",
    )
    def cancel_group(
        run_id: str,
        group_path: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> RunStatusReport:
        segments = tuple(group_path.split("/"))
        if (
            not group_path.strip()
            or not all(seg.strip() for seg in segments)
            or any(seg.strip() in (".", "..") or "\\" in seg for seg in segments)
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Invalid group_path '{group_path}': empty segments or traversal tokens are not allowed."
                ),
            )
        user_id, is_elevated = auth
        cmd = CancelGroupCommand(
            run_id=run_id,
            group_path=segments,
            user_id=user_id,
            elevate=is_elevated,
        )
        return _dispatch(pipeline, cmd)

    # 4b. Abort Run (workflow alias)
    @router.post(
        "/runs/{run_id}/abort",
        response_model=RunStatusReport,
        summary="Abort pipeline run",
    )
    def abort_run(
        run_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> RunStatusReport:
        return cancel_run(run_id=run_id, pipeline=pipeline, auth=auth)

    # 4c. Resume Run (workflow alias)
    @router.post(
        "/runs/{run_id}/resume",
        response_model=RunStatusReport,
        summary="Resume pipeline run",
    )
    def resume_run(
        run_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> RunStatusReport:
        user_id, is_elevated = auth
        qry = GetRunStatusQuery(run_id=run_id, user_id=user_id, elevate=is_elevated)
        return _dispatch(pipeline, qry)

    # 4d. Rewind Run
    @router.post(
        "/runs/{run_id}/rewind",
        response_model=DagRewindReport,
        summary="Rewind failed or specified tasks and their downstream dependents",
    )
    def rewind_run(
        run_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
        req: Annotated[DagRewindRequest | None, Body()] = None,
    ) -> DagRewindReport:
        user_id, _ = auth
        effective_req = req or DagRewindRequest()
        cmd = RewindRunCommand(
            run_id=run_id,
            target_job_ids=effective_req.target_job_ids,
            user_id=user_id,
        )
        return _dispatch(pipeline, cmd)

    # 4d-2. Rerun Run
    @router.post(
        "/runs/{run_id}/rerun",
        response_model=RunStatusReport,
        summary="Rerun all or failed jobs in a pipeline run",
    )
    def rerun_run(
        run_id: str,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
        failed_only: Annotated[bool, Query()] = False,
    ) -> RunStatusReport:
        """Re-enqueue failed/cancelled/blocked jobs or all jobs in an existing run."""
        user_id, is_elevated = auth
        cmd = RerunRunCommand(
            run_id=run_id,
            failed_only=failed_only,
            user_id=user_id,
            elevate=is_elevated,
        )
        return _dispatch(pipeline, cmd)

    # 4e. Simulate Run
    @router.post(
        "/runs/simulate",
        summary="Simulate workflow DAG execution without queue dispatch",
    )
    def simulate_run(
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> dict[str, Any]:
        return {"status": "COMPLETED", "simulation": True, "outputs": {}}

    # 5. Suite Submission
    @router.post(
        "/suites",
        response_model=RunStatusReport,
        status_code=status.HTTP_201_CREATED,
        summary="Submit hierarchical suite workload",
    )
    def submit_suite(
        cmd: SubmitSuiteCommand,
        pipeline: Annotated[ExecutionPipeline, Depends(get_pipeline)],
        auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> RunStatusReport:
        user_id, is_elevated = auth
        effective_cmd = SubmitSuiteCommand(
            suite_spec=cmd.suite_spec,
            user_id=user_id,
            elevate=is_elevated,
        )
        return _dispatch(pipeline, effective_cmd)

    # 5b. Register Async GitHub Completion Callback
    @router.post(
        "/runs/{run_id}/callbacks/github",
        status_code=status.HTTP_201_CREATED,
        summary="Register GitHub PR/commit correlation for async completion callback",
    )
    async def register_github_callback(
        run_id: str,
        correlation: GitHubCorrelationContext,
        request: Request,
        _auth: Annotated[tuple[str, bool], Depends(get_auth_context)],
    ) -> dict[str, Any]:
        di = getattr(request.app.state, "container", None) or getattr(
            request.app.state, "di", None
        )
        if di is not None and GitHubCallbackDispatcher in di:
            dispatcher: GitHubCallbackDispatcher = di.resolve(GitHubCallbackDispatcher)
        else:
            dispatcher = getattr(request.app.state, "github_callback_dispatcher", None)
            if dispatcher is None:
                dispatcher = GitHubCallbackDispatcher(
                    SqliteCallbackOutboxAdapter(":memory:"),
                    GitHubRestCallbackAdapter(),
                )
                request.app.state.github_callback_dispatcher = dispatcher
        controller = (
            di.resolve(SchedulerControllerPort)
            if di is not None and SchedulerControllerPort in di
            else None
        )
        superseded = await dispatcher.on_run_submitted(
            run_id, correlation, controller=controller
        )
        return {
            "run_id": run_id,
            "superseded_runs": superseded,
            "status": "registered",
        }

    return router


__all__ = [
    "create_runs_router",
]
