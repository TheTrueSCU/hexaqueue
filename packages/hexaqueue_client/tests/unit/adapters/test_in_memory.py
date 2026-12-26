"""Unit tests for hexaqueue_client.adapters.in_memory."""

from __future__ import annotations

import pytest

from hexaqueue_client.adapters.in_memory import InMemoryHexaqueueClient
from hexaqueue_client.domain.models import (
    ClientResponseError,
    JobSubmitRequest,
    RunSubmitRequest,
)


def test_in_memory_client_lifecycle() -> None:
    """InMemoryHexaqueueClient tracks jobs, runs, cancellations, and teams."""
    client = InMemoryHexaqueueClient(teams=[{"id": "core"}])
    job_id = client.submit_job(JobSubmitRequest(task_id="j-1", callable_name="fn"))
    assert client.get_job(job_id).state == "PENDING"
    assert client.cancel_job(job_id) is True
    assert client.get_job(job_id).state == "CANCELLED"
    assert client.cancel_job(job_id) is False
    assert client.cancel_job("missing") is False

    client.complete_job("j-2", result={"sum": 10})
    assert client.get_job("j-2").result == {"sum": 10}

    run_id = client.submit_run(RunSubmitRequest(run_id="r-1", name="daily"))
    assert client.get_run(run_id).state == "PENDING"
    assert client.list_teams() == [{"id": "core"}]

    with pytest.raises(ClientResponseError):
        client.get_job("unknown")
    with pytest.raises(ClientResponseError):
        client.get_run("unknown")
    client.close()
