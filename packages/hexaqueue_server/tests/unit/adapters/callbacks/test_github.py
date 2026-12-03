"""Unit tests for ``GitHubRestCallbackAdapter``."""

from __future__ import annotations

import json

import httpx
import pytest

from hexaqueue_server.adapters.callbacks.github import GitHubRestCallbackAdapter
from hexaqueue_server.domain.callbacks import (
    CallbackKind,
    CallbackOutboxRecord,
    GitHubCorrelationContext,
)


@pytest.mark.asyncio
async def test_github_rest_adapter_check_run_and_dispatch() -> None:
    """Verify Check Run create/complete and repository_dispatch payloads."""
    seen: list[tuple[str, str, dict[str, object]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append((request.method, request.url.path, body))
        if request.url.path.endswith("/dispatches"):
            return httpx.Response(204)
        return httpx.Response(201, json={"id": 777})

    adapter = GitHubRestCallbackAdapter(
        token_provider=lambda: "ghs_ephemeral_token",
        transport=httpx.MockTransport(_handler),
    )
    corr = GitHubCorrelationContext(
        repository="TheTrueSCU/hexaqueue",
        head_sha="a" * 40,
        gh_run_id="555",
        pr_number=227,
        callback_kind=CallbackKind.CHECK_RUN,
    )
    create_res = await adapter.create_check_run_in_progress("run-1", corr)
    assert create_res.delivered is True
    assert create_res.external_id == "777"

    rec = CallbackOutboxRecord(
        idempotency_key="run-1:COMPLETED",
        run_id="run-1",
        correlation=corr.model_copy(update={"check_run_id": "777"}),
        terminal_status="COMPLETED",
        summary="Passed 100%",
    )
    complete_res = await adapter.complete_check_run(rec)
    assert complete_res.delivered is True

    dispatch_res = await adapter.emit_repository_dispatch(
        rec.model_copy(
            update={
                "correlation": corr.model_copy(
                    update={"callback_kind": CallbackKind.REPOSITORY_DISPATCH}
                )
            }
        )
    )
    assert dispatch_res.delivered is True
    assert seen[0][0] == "POST"
    assert seen[0][1] == "/repos/TheTrueSCU/hexaqueue/check-runs"
    assert seen[1][0] == "PATCH"
    assert seen[1][1] == "/repos/TheTrueSCU/hexaqueue/check-runs/777"
    assert seen[2][0] == "POST"
    assert seen[2][1] == "/repos/TheTrueSCU/hexaqueue/dispatches"
