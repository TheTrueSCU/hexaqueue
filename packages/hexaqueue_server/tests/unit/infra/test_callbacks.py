"""Unit tests for ``GitHubCallbackDispatcher``."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import TerminalOutcome
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_server.adapters.callbacks.github import GitHubRestCallbackAdapter
from hexaqueue_server.adapters.callbacks.outbox import SqliteCallbackOutboxAdapter
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.domain.callbacks import GitHubCorrelationContext
from hexaqueue_server.domain.models import RunSubmission
from hexaqueue_server.infra.callbacks import GitHubCallbackDispatcher


@pytest.mark.asyncio
async def test_dispatcher_dedups_pr_runs_and_retries_failed_callbacks() -> None:
    """Verify PR head_sha deduplication cancels older run and outbox retries transient 502."""
    attempts = {"patch": 0}

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/check-runs"):
            return httpx.Response(201, json={"id": 888})
        attempts["patch"] += 1
        if attempts["patch"] == 1:
            return httpx.Response(502)
        return httpx.Response(200, json={"id": 888})

    outbox = SqliteCallbackOutboxAdapter(":memory:")
    gh = GitHubRestCallbackAdapter(
        token_provider=lambda: "tok",
        transport=httpx.MockTransport(_handler),
    )
    dispatcher = GitHubCallbackDispatcher(outbox, gh)

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="run-1", name="old-sha"),
            jobs=[JobSpec(id="j1", run_id="run-1", name="j1", command="echo 1")],
        )
    )
    await dispatcher.on_run_submitted(
        "run-1",
        GitHubCorrelationContext(
            repository="TheTrueSCU/hexaqueue",
            head_sha="1" * 40,
            gh_run_id="10",
            pr_number=227,
        ),
        controller=controller,
    )

    await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="run-2", name="new-sha"),
            jobs=[JobSpec(id="j2", run_id="run-2", name="j2", command="echo 2")],
        )
    )
    superseded = await dispatcher.on_run_submitted(
        "run-2",
        GitHubCorrelationContext(
            repository="TheTrueSCU/hexaqueue",
            head_sha="2" * 40,
            gh_run_id="11",
            pr_number=227,
        ),
        controller=controller,
    )
    assert superseded == ["run-1"]
    j1_after = await controller.get_job("j1")
    assert j1_after.outcome == TerminalOutcome.CANCELLED

    now = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    first_res = await dispatcher.on_run_completed("run-2", "COMPLETED", now=now)
    assert first_res is not None
    assert first_res.delivered is False
    assert first_res.status_code == 502

    # Retry after 2^1 = 2s backoff succeeds
    flushed = await dispatcher.flush_pending(now=now + timedelta(seconds=3))
    assert flushed == 1
    assert await dispatcher.flush_pending(now=now + timedelta(seconds=10)) == 0
    outbox.close()
