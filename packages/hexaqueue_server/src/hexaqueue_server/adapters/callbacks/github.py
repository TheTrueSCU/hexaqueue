"""GitHub REST adapter for Check Run and ``repository_dispatch`` callbacks.

Notes/Architectural Intent:
    Resolves short-lived GitHub App / PAT credentials strictly at request time
    (never persisted in SQLite outbox rows) and maps Hexaqueue terminal outcomes
    to GitHub Check Run conclusions or ``repository_dispatch`` events (ADR-009).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import httpx

from hexaqueue_server.domain.callbacks import (
    CallbackDeliveryResult,
    CallbackOutboxRecord,
    GitHubCorrelationContext,
)
from hexaqueue_server.ports.callbacks import GitHubCallbackPort

_CONCLUSION_MAP: dict[str, str] = {
    "COMPLETED": "success",
    "FAILED": "failure",
    "CANCELLED": "cancelled",
}


def _default_token_provider() -> str:
    """Resolve GitHub App / CI callback token from environment at call time."""
    return (
        os.environ.get("HEXAQUEUE_GITHUB_APP_TOKEN")
        or os.environ.get("GITHUB_TOKEN")
        or ""
    ).strip()


class GitHubRestCallbackAdapter(GitHubCallbackPort):
    """HTTPX-based ``GitHubCallbackPort`` implementation."""

    def __init__(
        self,
        *,
        api_base_url: str = "https://api.github.com",
        token_provider: Callable[[], str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        """Initialize the GitHub REST callback adapter.

        Args:
            api_base_url: GitHub REST API base URL.
            token_provider: Callable returning the short-lived bearer token.
            transport: Optional ``httpx.AsyncBaseTransport`` for hermetic tests.
            timeout_seconds: Request timeout in seconds.
        """
        self._api_base_url = api_base_url.rstrip("/")
        self._token_provider = token_provider or _default_token_provider
        self._transport = transport
        self._timeout_seconds = timeout_seconds

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token = self._token_provider().strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _post_or_patch(
        self,
        method: str,
        path: str,
        payload: dict[str, Any],
    ) -> CallbackDeliveryResult:
        url = f"{self._api_base_url}{path}"
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=self._timeout_seconds,
            ) as client:
                resp = await client.request(
                    method, url, json=payload, headers=self._build_headers()
                )
        except httpx.HTTPError as exc:
            return CallbackDeliveryResult(
                delivered=False,
                error=f"HTTP transport error: {type(exc).__name__}",
            )

        if 200 <= resp.status_code < 300:
            external_id: str | None = None
            if resp.content:
                try:
                    data = resp.json()
                    if isinstance(data, dict) and data.get("id") is not None:
                        external_id = str(data["id"])
                except ValueError:
                    external_id = None
            return CallbackDeliveryResult(
                delivered=True,
                status_code=resp.status_code,
                external_id=external_id,
            )

        return CallbackDeliveryResult(
            delivered=False,
            status_code=resp.status_code,
            error=f"GitHub API returned HTTP {resp.status_code}",
        )

    async def create_check_run_in_progress(
        self, run_id: str, correlation: GitHubCorrelationContext
    ) -> CallbackDeliveryResult:
        """Create an ``in_progress`` GitHub Check Run for ``head_sha``."""
        payload: dict[str, Any] = {
            "name": correlation.check_name,
            "head_sha": correlation.head_sha,
            "external_id": run_id,
            "status": "in_progress",
        }
        if correlation.details_url:
            payload["details_url"] = correlation.details_url
        return await self._post_or_patch(
            "POST",
            f"/repos/{correlation.repository}/check-runs",
            payload,
        )

    async def complete_check_run(
        self, record: CallbackOutboxRecord
    ) -> CallbackDeliveryResult:
        """Complete an existing Check Run (or create a completed Check Run)."""
        corr = record.correlation
        conclusion = _CONCLUSION_MAP.get(record.terminal_status.upper(), "failure")
        payload: dict[str, Any] = {
            "name": corr.check_name,
            "status": "completed",
            "conclusion": conclusion,
            "output": {
                "title": f"Hexaqueue Run {record.run_id}: {record.terminal_status}",
                "summary": record.summary
                or f"Hexaqueue run `{record.run_id}` finished with `{record.terminal_status}`.",
            },
        }
        if corr.details_url:
            payload["details_url"] = corr.details_url

        if corr.check_run_id:
            return await self._post_or_patch(
                "PATCH",
                f"/repos/{corr.repository}/check-runs/{corr.check_run_id}",
                payload,
            )

        payload["head_sha"] = corr.head_sha
        payload["external_id"] = record.run_id
        return await self._post_or_patch(
            "POST",
            f"/repos/{corr.repository}/check-runs",
            payload,
        )

    async def emit_repository_dispatch(
        self, record: CallbackOutboxRecord
    ) -> CallbackDeliveryResult:
        """Emit ``POST /repos/{owner}/{repo}/dispatches`` for two-phase CI."""
        corr = record.correlation
        payload: dict[str, Any] = {
            "event_type": "hexaqueue-run-completed",
            "client_payload": {
                "hexaqueue_run_id": record.run_id,
                "gh_run_id": corr.gh_run_id,
                "head_sha": corr.head_sha,
                "pr_number": corr.pr_number,
                "status": record.terminal_status,
                "summary": record.summary,
            },
        }
        return await self._post_or_patch(
            "POST",
            f"/repos/{corr.repository}/dispatches",
            payload,
        )


__all__ = ["GitHubRestCallbackAdapter"]
