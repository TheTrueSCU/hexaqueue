"""Test dispatch client adapters connecting pytest to Hexaqueue clusters.

Notes/Architectural Intent:
    Provides HTTP/REST communication with hexaqueue-server for remote execution
    alongside InMemoryTestDispatchClient for hermetic testing, local fallbacks,
    and property test verification.
"""

import uuid
from typing import Any

import httpx

from hexaqueue_client import (
    AsyncHttpHexaqueueClient,
    ClientConfig,
    ClientResponseError,
    HexaqueueClientError,
    HttpHexaqueueClient,
)
from pytest_hexaqueue.adapters.github_oidc import fetch_github_oidc_token
from pytest_hexaqueue.domain.delta import WorkspaceDeltaBundle
from pytest_hexaqueue.domain.outcome import (
    SliceOutcomeReport,
    TestOutcomeItem,
)
from pytest_hexaqueue.domain.slice import TestRunSession
from pytest_hexaqueue.ports.client import HexaqueueTestDispatchPort


class HexaqueueTestDispatchClient(HexaqueueTestDispatchPort):
    """Production client dispatching test runs to Hexaqueue cluster controllers.

    Args:
        server_url: Base URL of the Hexaqueue controller.
        timeout_seconds: HTTP request timeout limit.
        api_token: Optional Bearer authentication token for secure control-plane communication.

    Notes/Architectural Intent:
        Enforces separation of control-plane authentication from compute-plane CSP credentials.
        The client passes an optional Bearer token to authenticate with the Hexaqueue cluster
        controller without requiring any CSP admin keys or cloud SDK access on the test runner.
    """

    def __init__(
        self,
        server_url: str = "http://127.0.0.1:8000",
        timeout_seconds: float = 300.0,
        api_token: str | None = None,
        *,
        github_oidc_token: str | None = None,
        oidc_audience: str | None = None,
        require_github_oidc: bool | None = None,
    ) -> None:
        self.server_url = server_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.api_token = api_token
        self.github_oidc_token = github_oidc_token
        self.oidc_audience = oidc_audience
        self.require_github_oidc = require_github_oidc

    def _headers(self) -> dict[str, str]:
        """Build request headers including Bearer authorization when configured."""
        headers: dict[str, str] = {}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
        if self.github_oidc_token:
            headers["X-Hexaqueue-GitHub-OIDC"] = self.github_oidc_token
        return headers

    async def _async_headers(self) -> dict[str, str]:
        """Build request headers including dynamically fetched GitHub OIDC JWT."""
        headers = self._headers()
        if "X-Hexaqueue-GitHub-OIDC" not in headers:
            oidc_token = await fetch_github_oidc_token(
                audience=self.oidc_audience,
                require_oidc=self.require_github_oidc,
                timeout_seconds=min(10.0, self.timeout_seconds),
            )
            if oidc_token:
                headers["X-Hexaqueue-GitHub-OIDC"] = oidc_token
        return headers

    def _async_sdk(
        self,
        http_client: httpx.AsyncClient,
        timeout: float,
    ) -> AsyncHttpHexaqueueClient:
        """Build an ``AsyncHttpHexaqueueClient`` bound to ``http_client``."""
        return AsyncHttpHexaqueueClient(
            ClientConfig(
                base_url=self.server_url,
                api_token=self.api_token,
                timeout_seconds=timeout,
            ),
            client=http_client,
        )

    async def health_check(self) -> bool:
        """Query cluster controller health status endpoint."""
        timeout = min(10.0, self.timeout_seconds)
        try:
            async with httpx.AsyncClient(
                timeout=timeout, headers=self._headers()
            ) as client:
                sdk = self._async_sdk(client, timeout)
                await sdk._request("GET", "/health")
                return True
        except (HexaqueueClientError, httpx.HTTPError, OSError):
            return False

    async def find_collateral_by_checksum(self, sha256_checksum: str) -> str | None:
        """Query cluster CAS for an approved collateral bundle matching a SHA-256 digest."""
        clean_sha = sha256_checksum.strip().lower()
        timeout = min(15.0, self.timeout_seconds)
        try:
            headers = await self._async_headers()
            async with httpx.AsyncClient(timeout=timeout, headers=headers) as client:
                sdk = self._async_sdk(client, timeout)
                data = await sdk._request("GET", f"/v1/collateral/checksum/{clean_sha}")
                if isinstance(data, dict) and data.get("id"):
                    state = data.get("state")
                    if state in ("APPROVED", "UPLOADED", "SCANNING"):
                        return str(data["id"])
                return None
        except (HexaqueueClientError, httpx.HTTPError, OSError):
            return None

    async def upload_collateral_bundle(
        self,
        archive_bytes: bytes,
        sha256_checksum: str,
        filename: str = "workspace.tar.gz",
    ) -> str:
        """Register and stage a compressed collateral bundle in cluster CAS."""
        headers = await self._async_headers()
        clean_sha = sha256_checksum.strip().lower()

        # Step 1: Check CAS cache first
        cached_id = await self.find_collateral_by_checksum(clean_sha)
        if cached_id is not None:
            return cached_id

        # Step 2: Stream payload to /v1/collateral/stage atomic staging endpoint
        try:
            stage_headers = dict(headers)
            stage_headers["Content-Type"] = "application/octet-stream"
            stage_headers["X-Collateral-Name"] = filename
            stage_headers["X-Collateral-SHA256"] = clean_sha

            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, headers=stage_headers
            ) as client:
                resp = await client.post(
                    f"{self.server_url}/v1/collateral/stage",
                    content=archive_bytes,
                )
                if resp.status_code in (200, 201):
                    data = resp.json()
                    return str(data["id"])

                msg = (
                    f"Failed to stage collateral: HTTP {resp.status_code} - {resp.text}"
                )
                raise ConnectionError(msg)
        except (httpx.HTTPError, OSError) as exc:
            msg = f"Hexaqueue cluster collateral staging failed: {exc}"
            raise ConnectionError(msg) from exc

    async def dispatch_run(
        self,
        session: TestRunSession,
        bundle: WorkspaceDeltaBundle | None = None,
    ) -> list[SliceOutcomeReport]:
        """Dispatch test slices to controller via HTTP API."""
        payload: dict[str, Any] = {
            "session_id": session.session_id,
            "collateral_id": session.collateral_id,
            "pool": session.pool,
            "free_tier": session.free_tier,
            "container": session.container,
            "container_image": session.container_image,
            "coverage_sources": session.coverage_sources,
            "slices": [s.model_dump() for s in session.slices],
            "bundle": bundle.model_dump() if bundle else None,
            "git_commit": session.git_commit,
            "git_ref": session.git_ref,
        }

        try:
            headers = await self._async_headers()
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, headers=headers
            ) as client:
                sdk = self._async_sdk(client, self.timeout_seconds)
                data = await sdk._request("POST", "/v1/test/runs", payload=payload)
                raw_reports = data.get("reports", []) if isinstance(data, dict) else []
                return [SliceOutcomeReport.model_validate(r) for r in raw_reports]
        except ClientResponseError as exc:
            msg = f"Failed to submit test run: HTTP {exc.status_code} - {exc.message}"
            raise ConnectionError(msg) from exc
        except (HexaqueueClientError, httpx.HTTPError, OSError) as exc:
            msg = f"Hexaqueue cluster at '{self.server_url}' is unreachable: {exc}"
            raise ConnectionError(msg) from exc

    async def cancel_run(self, session_id: str) -> bool:
        """Request server-side cancellation of a remote distributed test session.

        Args:
            session_id: Unique TestRunSession identifier to cancel.

        Returns:
            True if the controller accepted cancellation (200/202/204), False otherwise.

        Notes/Architectural Intent:
            Called when local execution times out, catches SIGINT/SIGTERM, or aborts
            before fallback so remote workers immediately evict orphaned leases.
        """
        timeout = min(5.0, self.timeout_seconds)
        try:
            headers = await self._async_headers()
            async with httpx.AsyncClient(timeout=timeout, headers=headers) as client:
                sdk = self._async_sdk(client, timeout)
                await sdk._request("POST", f"/v1/test/runs/{session_id}/cancel")
                return True
        except (HexaqueueClientError, httpx.HTTPError, OSError):
            return False

    def cancel_run_sync(self, session_id: str) -> bool:
        """Synchronously request cancellation from a signal handler context.

        Args:
            session_id: Unique TestRunSession identifier to cancel.

        Returns:
            True if cancellation was accepted, False otherwise.
        """
        timeout = min(5.0, self.timeout_seconds)
        try:
            with httpx.Client(timeout=timeout, headers=self._headers()) as http_client:
                sdk = HttpHexaqueueClient(
                    ClientConfig(
                        base_url=self.server_url,
                        api_token=self.api_token,
                        timeout_seconds=timeout,
                    ),
                    client=http_client,
                )
                sdk._request("POST", f"/v1/test/runs/{session_id}/cancel")
                return True
        except (HexaqueueClientError, httpx.HTTPError, OSError):
            return False


class InMemoryTestDispatchClient(HexaqueueTestDispatchPort):
    """In-memory simulation and test oracle for hermetic pytest execution.

    Notes/Architectural Intent:
        Enables offline developer workflows, dual-oracle state testing, and local fallback
        by simulating multi-worker distributed slice execution in-process.
    """

    def __init__(
        self,
        default_provider: str = "LOCAL",
        is_free_tier: bool = False,
        fail_nodeids: set[str] | None = None,
        is_healthy: bool = True,
    ) -> None:
        self.default_provider = default_provider
        self.is_free_tier = is_free_tier
        self.fail_nodeids = fail_nodeids or set()
        self.is_healthy = is_healthy
        self.dispatched_sessions: list[TestRunSession] = []
        self.cancelled_sessions: list[str] = []
        self._collateral_store: dict[str, str] = {}

    async def cancel_run(self, session_id: str) -> bool:
        """Record session cancellation against the in-memory test oracle."""
        self.cancelled_sessions.append(session_id)
        return True

    async def health_check(self) -> bool:
        """Return configured simulated health status."""
        return self.is_healthy

    async def find_collateral_by_checksum(self, sha256_checksum: str) -> str | None:
        """Find simulated approved collateral by checksum."""
        return self._collateral_store.get(sha256_checksum.strip().lower())

    async def upload_collateral_bundle(
        self,
        archive_bytes: bytes,
        sha256_checksum: str,
        filename: str = "workspace.tar.gz",
    ) -> str:
        """Simulate registering and staging a collateral bundle."""
        clean_sha = sha256_checksum.strip().lower()
        if clean_sha in self._collateral_store:
            return self._collateral_store[clean_sha]
        cid = f"col-mock-{uuid.uuid4().hex[:12]}"
        self._collateral_store[clean_sha] = cid
        return cid

    async def dispatch_run(
        self,
        session: TestRunSession,
        bundle: WorkspaceDeltaBundle | None = None,
    ) -> list[SliceOutcomeReport]:
        """Simulate distributed execution of each slice across mock providers."""
        if not self.is_healthy:
            msg = "Simulated cluster is unhealthy or unreachable"
            raise ConnectionError(msg)

        self.dispatched_sessions.append(session)
        reports: list[SliceOutcomeReport] = []

        # Simulated CSP pool cycle for multi-cloud demonstration
        providers = ["OCI", "GCP", "AWS", "AZURE", "LOCAL"]

        for slice_spec in session.slices:
            assigned_provider = (
                providers[slice_spec.slice_index % len(providers)]
                if session.free_tier
                else self.default_provider
            )

            outcomes: list[TestOutcomeItem] = []
            for nodeid in slice_spec.test_nodeids:
                if nodeid in self.fail_nodeids:
                    outcomes.append(
                        TestOutcomeItem(
                            nodeid=nodeid,
                            outcome="failed",
                            duration_seconds=0.05,
                            longrepr=f"AssertionError: Simulated test failure for {nodeid}",
                            stderr="Captured error log",
                        )
                    )
                else:
                    outcomes.append(
                        TestOutcomeItem(
                            nodeid=nodeid,
                            outcome="passed",
                            duration_seconds=0.02,
                            stdout="Captured stdout trace",
                        )
                    )

            reports.append(
                SliceOutcomeReport(
                    slice_id=slice_spec.slice_id,
                    slice_index=slice_spec.slice_index,
                    worker_id=f"worker-{assigned_provider.lower()}-{slice_spec.slice_index}",
                    provider=assigned_provider,
                    is_free_tier=session.free_tier,
                    outcomes=outcomes,
                    duration_seconds=max(0.1, len(slice_spec.test_nodeids) * 0.02),
                )
            )

        return reports


__all__ = [
    "HexaqueueTestDispatchClient",
    "InMemoryTestDispatchClient",
]
