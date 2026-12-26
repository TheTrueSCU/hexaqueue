"""Unit tests for hexaqueue_client.domain.models."""

from __future__ import annotations

import pytest

from hexaqueue_client.domain.models import (
    ClientConfig,
    ClientResponseError,
    JobSubmitRequest,
    RunSubmitRequest,
)


def test_client_config_validation() -> None:
    """ClientConfig rejects empty URLs, bad schemes, and non-positive timeouts."""
    cfg = ClientConfig(base_url="https://hq.example.com", api_token="tok")
    assert cfg.api_token == "tok"

    with pytest.raises(ValueError, match="empty"):
        ClientConfig(base_url="  ")
    with pytest.raises(ValueError, match="http://"):
        ClientConfig(base_url="ftp://hq.example.com")
    with pytest.raises(ValueError, match="positive"):
        ClientConfig(timeout_seconds=0)


def test_request_serialization_and_error_formatting() -> None:
    """Request DTOs serialize cleanly and ClientResponseError stores status_code."""
    job_dict = JobSubmitRequest(
        task_id="t-1",
        callable_name="pkg.fn",
        payload={"args": [1]},
        pool="shared",
        team_id="core",
        owner="alice",
        tags=("batch",),
    ).to_dict()
    assert job_dict["callable"] == "pkg.fn"
    assert job_dict["tags"] == ["batch"]

    run_dict = RunSubmitRequest(run_id="r-1", name="nightly", tags=("ci",)).to_dict()
    assert run_dict["name"] == "nightly"

    err = ClientResponseError(404, "not found")
    assert err.status_code == 404
    assert "404" in str(err)
