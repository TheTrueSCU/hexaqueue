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


@pytest.mark.asyncio
async def test_github_rest_adapter_commit_status_and_error_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify commit status, completed check-run fallback, validation, and HTTP errors."""
    monkeypatch.setenv("HEXAQUEUE_GITHUB_APP_TOKEN", "env_tok")
    corr = GitHubCorrelationContext(
        repository="TheTrueSCU/hexaqueue",
        head_sha="b" * 40,
        gh_run_id="556",
        callback_kind=CallbackKind.CHECK_RUN,
        details_url="https://ci.example/run/1",
    )

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer env_tok"
        return httpx.Response(201, content=b"not-json")

    adapter = GitHubRestCallbackAdapter(transport=httpx.MockTransport(_ok_handler))
    status_res = await adapter.set_commit_status(
        "run-2", corr, state="success", description="All slices passed"
    )
    assert status_res.delivered is True
    assert status_res.external_id is None

    rec_no_id = CallbackOutboxRecord(
        idempotency_key="run-2:FAILED",
        run_id="run-2",
        correlation=corr,
        terminal_status="FAILED",
    )
    post_res = await adapter.complete_check_run(rec_no_id)
    assert post_res.delivered is True

    bad_repo_corr = corr.model_copy(update={"repository": "bad/repo/extra"})
    with pytest.raises(ValueError, match="Invalid GitHub repository slug"):
        await adapter.create_check_run_in_progress("run-3", bad_repo_corr)

    bad_id_rec = rec_no_id.model_copy(
        update={"correlation": corr.model_copy(update={"check_run_id": "abc"})}
    )
    with pytest.raises(ValueError, match="Invalid GitHub check_run_id"):
        await adapter.complete_check_run(bad_id_rec)

    def _err_status(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    err_adapter = GitHubRestCallbackAdapter(
        token_provider=lambda: "",
        transport=httpx.MockTransport(_err_status),
    )
    err_res = await err_adapter.set_commit_status("run-4", corr, state="failure")
    assert err_res.delivered is False
    assert err_res.status_code == 502

    def _net_err(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    net_adapter = GitHubRestCallbackAdapter(
        token_provider=lambda: "",
        transport=httpx.MockTransport(_net_err),
    )
    net_res = await net_adapter.set_commit_status("run-5", corr, state="error")
    assert net_res.delivered is False
    assert "ConnectError" in (net_res.error or "")

    with pytest.raises(ValueError, match="Invalid GitHub callback API path"):
        await adapter._post_or_patch("POST", "/repos/../../evil", {})
