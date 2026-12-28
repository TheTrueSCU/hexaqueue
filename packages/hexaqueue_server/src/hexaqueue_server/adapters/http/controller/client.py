"""HTTP remote controller adapter for distributed Hexaqueue clients.

Notes/Architectural Intent:
    Implements SchedulerControllerPort over HTTP against a separately running
    hexaqueue-server controller process so standalone dashboard and CLI deployments
    never disrupt active pipeline runs or compute worker leases.
"""

import asyncio
import os
import weakref
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import quote

import httpx
from hexastack_auth.adapters.github_oidc import fetch_github_actions_oidc_token
from hexastack_auth.domain.exceptions import OAuthProviderError
from pydantic import SecretStr

from hexaqueue_core.domain.cqrs import (
    ClusterStatsReport,
    PresignedDownloadUrl,
)
from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.explainability import (
    FairShareTreeReport,
    SchedulingDecisionReport,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import TerminalOutcome
from hexaqueue_core.domain.suite import SuiteSpec
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_server.adapters.http.controller.cluster_ops import _HttpClusterOpsMixin
from hexaqueue_server.domain.models import RunStatusReport, RunSubmission
from hexaqueue_server.ports.controller import SchedulerControllerPort


class HttpSchedulerControllerAdapter(_HttpClusterOpsMixin, SchedulerControllerPort):
    """Remote HTTP client adapter implementing SchedulerControllerPort.

    Args:
        base_url: Base URL of the central hexaqueue-server controller.
        admin_token: Optional admin bearer token wrapped in SecretStr.
        user_id: Acting service user identity forwarded via X-Hexaqueue-User.
        elevate: Whether to assert elevated privileges when calling controller APIs.
        timeout: HTTP request timeout in seconds.
        transport: Optional custom httpx transport (used for hermetic unit testing).

    Notes/Architectural Intent:
        Forwards CQRS controller calls to the central hexaqueue-server REST API
        (``/v1/*``) using ``httpx.AsyncClient``, preserving process isolation between
        the control plane, dashboard, and CLI clients. Supports task-local identity
        override via ``acting_as`` for per-command CLI authentication headers.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        *,
        admin_token: SecretStr | None = None,
        user_id: str = "dashboard",
        elevate: bool = True,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        github_oidc_token: str | None = None,
        oidc_audience: str | None = None,
        require_github_oidc: bool | None = None,
        api_token: SecretStr | None = None,
        active_role: str | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._admin_token = admin_token
        self._api_token = api_token
        self._active_role = active_role
        self._user_id = user_id
        self._elevate = elevate
        self._timeout = timeout
        self._transport = transport
        self._github_oidc_token = github_oidc_token
        self._oidc_audience = oidc_audience
        self._require_github_oidc = require_github_oidc
        self._auth_ctx: ContextVar[tuple[str, bool] | None] = ContextVar(
            f"http_controller_auth_{id(self)}", default=None
        )
        self._clients: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, httpx.AsyncClient
        ] = weakref.WeakKeyDictionary()

    def _get_client(self) -> httpx.AsyncClient:
        """Return a persistent ``httpx.AsyncClient`` bound to the current event loop."""
        loop = asyncio.get_running_loop()
        client = self._clients.get(loop)
        if client is None or client.is_closed:
            client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                transport=self._transport,
            )
            self._clients[loop] = client
        return client

    async def aclose(self) -> None:
        """Close the cached ``httpx.AsyncClient`` for the current event loop, if any."""
        loop = asyncio.get_running_loop()
        client = self._clients.pop(loop, None)
        if client is not None and not client.is_closed:
            await client.aclose()

    @contextmanager
    def acting_as(self, user_id: str, elevate: bool) -> Generator[None]:
        """Temporarily bind per-task caller identity headers for outbound HTTP calls.

        Args:
            user_id: Acting user identity for X-Hexaqueue-User header.
            elevate: Administrative elevation flag for X-Hexaqueue-Elevate header.

        Yields:
            None while the task-local ContextVar override is active.

        Notes/Architectural Intent:
            Ensures multi-user CLI invocations sharing a long-lived controller adapter
            propagate per-command ``--user`` and ``--admin`` flags safely across
            asyncio coroutines without mutating shared instance state.
        """
        token = self._auth_ctx.set((user_id, elevate))
        try:
            yield
        finally:
            self._auth_ctx.reset(token)

    def _headers(self) -> dict[str, str]:
        """Build outbound authentication and identity headers."""
        override = self._auth_ctx.get()
        uid, is_elevated = (
            override if override is not None else (self._user_id, self._elevate)
        )
        headers = {
            "X-Hexaqueue-User": uid,
            "X-Hexaqueue-Elevate": "true" if is_elevated else "false",
        }
        if self._admin_token is not None:
            headers["X-Hexaqueue-Admin-Token"] = self._admin_token.get_secret_value()
        if self._api_token is not None:
            headers["X-Hexaqueue-Token"] = self._api_token.get_secret_value()
        if self._active_role:
            headers["X-Hexaqueue-Active-Role"] = self._active_role
        if self._github_oidc_token:
            headers["X-Hexaqueue-GitHub-OIDC"] = self._github_oidc_token
        return headers

    async def _async_headers(self) -> dict[str, str]:
        """Build outbound headers including dynamically fetched GitHub OIDC JWT."""
        headers = self._headers()
        if "X-Hexaqueue-GitHub-OIDC" not in headers:
            audience = (
                self._oidc_audience
                or os.environ.get("HEXAQUEUE_GITHUB_OIDC_AUDIENCE", "hexaqueue")
            ).strip() or "hexaqueue"
            require_oidc = (
                self._require_github_oidc
                if self._require_github_oidc is not None
                else os.environ.get("HEXAQUEUE_REQUIRE_GITHUB_OIDC", "0") == "1"
            )
            try:
                oidc_token = await fetch_github_actions_oidc_token(
                    audience=audience,
                    require_oidc=require_oidc,
                    timeout_seconds=min(10.0, self._timeout),
                )
            except OAuthProviderError as exc:
                raise HexaqueueError(str(exc)) from exc
            if oidc_token:
                headers["X-Hexaqueue-GitHub-OIDC"] = oidc_token
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        """Execute an HTTP request against the remote controller API."""
        headers = await self._async_headers()
        try:
            client = self._get_client()
            response = await client.request(
                method, path, headers=headers, json=json_body
            )
        except httpx.HTTPError as exc:
            detail = str(exc).strip()
            exc_info = (
                f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
            )
            raise HexaqueueError(
                f"Failed to reach controller at {self._base_url}{path}: {exc_info}",
            ) from exc

        if response.is_error:
            detail = response.text
            try:
                payload = response.json()
                if isinstance(payload, dict) and "detail" in payload:
                    detail = str(payload["detail"])
            except ValueError:
                detail = response.text
            raise HexaqueueError(
                f"Controller HTTP {response.status_code} on {method} {path}: {detail}",
            )

        if not response.content:
            return None
        return response.json()

    async def submit_run(self, submission: RunSubmission) -> RunStatusReport:
        """Submit a DAG pipeline run to the remote controller.

        Args:
            submission: Complete RunSubmission specification.

        Returns:
            Initial RunStatusReport.

        Raises:
            HexaqueueError: If the controller rejects or fails the submission.
        """
        payload = {
            "run_spec": submission.run_spec.model_dump(mode="json"),
            "jobs": [job.model_dump(mode="json") for job in submission.jobs],
            "dependencies": submission.dependencies,
        }
        data = await self._request("POST", "/v1/runs", json_body=payload)
        return RunStatusReport.model_validate(data)

    async def submit_suite(self, suite_spec: SuiteSpec) -> RunStatusReport:
        """Compile and submit a hierarchical suite workload to the remote controller.

        Args:
            suite_spec: Hierarchical SuiteSpec payload.

        Returns:
            Initial RunStatusReport.

        Raises:
            HexaqueueError: If the controller rejects or fails suite submission.
        """
        payload = {"suite_spec": suite_spec.model_dump(mode="json")}
        data = await self._request("POST", "/v1/suites", json_body=payload)
        return RunStatusReport.model_validate(data)

    async def get_run_status(self, run_id: str) -> RunStatusReport:
        """Retrieve aggregated run status from the remote controller.

        Args:
            run_id: Unique pipeline run identifier.

        Returns:
            Current RunStatusReport.

        Raises:
            HexaqueueError: If the run is not found or controller request fails.
        """
        data = await self._request("GET", f"/v1/runs/{run_id}")
        return RunStatusReport.model_validate(data)

    async def get_job(self, job_id: str) -> JobSpec:
        """Retrieve metadata and status for an individual job.

        Args:
            job_id: Unique job identifier.

        Returns:
            JobSpec instance.

        Raises:
            HexaqueueError: If the job is not found or controller request fails.
        """
        data = await self._request("GET", f"/v1/jobs/{job_id}")
        return JobSpec.model_validate(data)

    async def update_job_outcome(
        self,
        job_id: str,
        outcome: TerminalOutcome,
        reason: str | None = None,
        walltime_seconds: float | None = None,
        consumed_credits: float | None = None,
    ) -> None:
        """Record the terminal outcome of an executed job on the remote controller.

        Args:
            job_id: Finished job identifier.
            outcome: Final TerminalOutcome.
            reason: Optional explanation or error message.
            walltime_seconds: Optional executed walltime in seconds.
            consumed_credits: Optional consumed credits.

        Raises:
            HexaqueueError: If the controller rejects the outcome update.
        """
        endpoint = (
            f"/v1/jobs/{job_id}/complete"
            if outcome == TerminalOutcome.COMPLETED
            else f"/v1/jobs/{job_id}/fail"
        )
        await self._request(
            "POST",
            endpoint,
            json_body={
                "reason": reason,
                "walltime_seconds": walltime_seconds,
                "consumed_credits": consumed_credits,
            },
        )

    async def cancel_run(self, run_id: str) -> RunStatusReport:
        """Cancel an in-flight run on the remote controller.

        Args:
            run_id: Pipeline run identifier to cancel.

        Returns:
            Updated RunStatusReport showing CANCELLED state.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        data = await self._request("POST", f"/v1/runs/{run_id}/cancel")
        return RunStatusReport.model_validate(data)

    async def cancel_group(
        self, run_id: str, group_path: Sequence[str]
    ) -> RunStatusReport:
        """Cancel all active jobs within a hierarchical group path on the remote controller.

        Args:
            run_id: Pipeline run identifier owning the target group.
            group_path: Hierarchical group path prefix segments to cancel.

        Returns:
            Updated RunStatusReport after cancelling the target subtree.

        Raises:
            HexaqueueError: If the controller request fails.

        Notes/Architectural Intent:
            URL-encodes individual path segments while keeping slash delimiters
            expected by the FastAPI ``{group_path:path}`` route parameter.
        """
        encoded_run_id = quote(run_id, safe="")
        encoded_group = "/".join(quote(segment, safe="") for segment in group_path)
        data = await self._request(
            "POST", f"/v1/runs/{encoded_run_id}/groups/{encoded_group}/cancel"
        )
        return RunStatusReport.model_validate(data)

    async def list_jobs(self) -> list[JobSpec]:
        """Retrieve all currently registered jobs from the remote controller.

        Returns:
            List of all JobSpec instances.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        data = await self._request("GET", "/v1/jobs")
        return [JobSpec.model_validate(item) for item in data]

    async def get_logs(self, job_id: str, *, tail: int | None = None) -> list[LogChunk]:
        """Retrieve execution log chunks for a job from the remote controller.

        Args:
            job_id: Target job identifier.
            tail: Optional maximum number of trailing log chunks.

        Returns:
            List of LogChunk entries.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        path = f"/v1/jobs/{job_id}/logs"
        if tail is not None:
            path = f"{path}?tail={tail}"
        data = await self._request("GET", path)
        return [LogChunk.model_validate(item) for item in data]

    async def get_job_log_download_url(
        self, job_id: str, *, expires_in_seconds: int = 900
    ) -> str:
        """Retrieve a preauthenticated log download URL from the remote controller.

        Args:
            job_id: Target job identifier.
            expires_in_seconds: Validity TTL for the signed download link.

        Returns:
            Direct presigned download URL string.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        data = await self._request(
            "GET",
            f"/v1/jobs/{job_id}/logs/download-url?expires_in_seconds={expires_in_seconds}",
        )
        return PresignedDownloadUrl.model_validate(data).download_url

    async def list_runs(self, *, limit: int | None = None) -> list[RunStatusReport]:
        """Retrieve currently registered pipeline runs from the remote controller.

        Args:
            limit: Optional maximum count of runs to return.

        Returns:
            List of RunStatusReport instances.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        path = "/v1/runs" if limit is None else f"/v1/runs?limit={limit}"
        data = await self._request("GET", path)
        return [RunStatusReport.model_validate(item) for item in data]

    async def cancel_job(self, job_id: str, *, cascade: bool = False) -> JobSpec:
        """Cancel an individual job on the remote controller.

        Args:
            job_id: Unique job identifier.
            cascade: If ``True``, also cancel transitive downstream dependents.

        Returns:
            Updated JobSpec with CANCELLED outcome.

        Raises:
            HexaqueueError: If the controller request fails.

        Notes/Architectural Intent:
            Omits the ``cascade`` query parameter when ``False`` so existing
            controller endpoints and wire traces stay unchanged by default.
        """
        encoded_job_id = quote(job_id, safe="")
        suffix = "?cascade=true" if cascade else ""
        data = await self._request("POST", f"/v1/jobs/{encoded_job_id}/cancel{suffix}")
        return JobSpec.model_validate(data)

    async def hold_job(self, job_id: str) -> JobSpec:
        """Place an administrative hold on a job via the remote controller.

        Args:
            job_id: Unique job identifier.

        Returns:
            Updated JobSpec in BLOCKED state.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        data = await self._request("POST", f"/v1/jobs/{job_id}/hold")
        return JobSpec.model_validate(data)

    async def release_job(self, job_id: str) -> JobSpec:
        """Release an administrative hold on a job via the remote controller.

        Args:
            job_id: Unique job identifier.

        Returns:
            Updated JobSpec returned to PENDING or appropriate state.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        data = await self._request("POST", f"/v1/jobs/{job_id}/release")
        return JobSpec.model_validate(data)

    async def rerun_job(self, job_id: str) -> JobSpec:
        """Re-enqueue an individual terminal or blocked job on the remote controller.

        Args:
            job_id: Unique job identifier.

        Returns:
            Updated JobSpec reset to PENDING with incremented ``retry_count``.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        encoded_job_id = quote(job_id, safe="")
        data = await self._request("POST", f"/v1/jobs/{encoded_job_id}/rerun")
        return JobSpec.model_validate(data)

    async def rerun_run(
        self,
        run_id: str,
        *,
        failed_only: bool = False,
    ) -> RunStatusReport:
        """Re-enqueue jobs within an existing run on the remote controller.

        Args:
            run_id: Pipeline run identifier.
            failed_only: When ``True``, rerun only failed/timed-out/cancelled/blocked jobs.

        Returns:
            Updated RunStatusReport reflecting re-enqueued jobs.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        encoded_run_id = quote(run_id, safe="")
        suffix = "?failed_only=true" if failed_only else ""
        data = await self._request("POST", f"/v1/runs/{encoded_run_id}/rerun{suffix}")
        return RunStatusReport.model_validate(data)

    async def explain_job(self, job_id: str) -> SchedulingDecisionReport:
        """Retrieve placement and priority diagnostics for a job from the remote controller.

        Args:
            job_id: Unique job identifier.

        Returns:
            SchedulingDecisionReport from ``GET /v1/jobs/{job_id}/explain``.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        data = await self._request("GET", f"/v1/jobs/{job_id}/explain")
        return SchedulingDecisionReport.model_validate(data)

    async def get_fairshare_tree(self) -> FairShareTreeReport:
        """Retrieve the fair-share hierarchy tree from the remote controller.

        Returns:
            FairShareTreeReport from ``GET /v1/fairshare``.

        Raises:
            HexaqueueError: If the controller request fails.
        """
        data = await self._request("GET", "/v1/fairshare")
        return FairShareTreeReport.model_validate(data)

    async def get_queue_stats(self) -> ClusterStatsReport:
        """Retrieve aggregate cluster statistics from the remote controller.

        Returns:
            ClusterStatsReport from ``GET /v1/stats``.

        Raises:
            HexaqueueError: If the controller request fails.

        Notes/Architectural Intent:
            Ensures remote CLI and dashboard clients read authoritative active-worker
            and backlog counters computed by the remote control plane rather than
            synthesizing counts locally.
        """
        data = await self._request("GET", "/v1/stats")
        return ClusterStatsReport.model_validate(data)
