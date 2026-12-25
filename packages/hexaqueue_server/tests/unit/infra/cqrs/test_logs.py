"""Unit tests for logs and presigned storage CQRS handlers."""

import asyncio
from typing import Any

import pytest

from hexaqueue_core.domain.cqrs import (
    GetJobLogDownloadUrlQuery,
    GetLogsQuery,
    NotifyLogUploadCompleteCommand,
    RequestLogUploadUrlCommand,
)
from hexaqueue_core.domain.exceptions import PermissionDeniedError
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import TerminalOutcome
from hexaqueue_core.domain.retention import LogRetentionTier
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_server.domain.models import RunSubmission


def test_get_logs_query(hermetic_cqrs_pipeline: tuple[Any, Any]) -> None:
    """Verify querying log chunks with various tailing parameters."""
    _, pipeline = hermetic_cqrs_pipeline

    logs_one = pipeline.execute(GetLogsQuery(job_id="job-log-1", tail=1, elevate=True))
    assert len(logs_one) == 1
    assert "Execution complete" in logs_one[0].content

    logs_full = pipeline.execute(
        GetLogsQuery(job_id="job-log-1", tail=None, elevate=True)
    )
    assert len(logs_full) == 2

    logs_over = pipeline.execute(
        GetLogsQuery(job_id="job-log-1", tail=10, elevate=True)
    )
    assert len(logs_over) == 2


def test_presigned_log_flow(hermetic_cqrs_pipeline: tuple[Any, Any]) -> None:
    """Verify presigned upload token request, completion callback, and download URL generation."""
    _, pipeline = hermetic_cqrs_pipeline

    # 1. Request presigned upload token
    token = pipeline.execute(
        RequestLogUploadUrlCommand(
            job_id="job-log-1",
            outcome=TerminalOutcome.COMPLETED,
            size_bytes=512,
            expires_in_seconds=300,
            elevate=True,
        )
    )
    upload_url = token.upload_url
    assert "upload/logs/job-log-1/stdout_stderr.log" in upload_url
    assert token.retention_policy.tier == LogRetentionTier.SHORT_PASS

    # 2. Complete notification
    complete_res = pipeline.execute(
        NotifyLogUploadCompleteCommand(
            job_id="job-log-1",
            storage_key=token.storage_key,
            sha256_checksum="b" * 64,
            size_bytes=512,
            elevate=True,
        )
    )
    assert complete_res["status"] == "recorded"

    # 3. Request presigned download URL
    dl = pipeline.execute(
        GetJobLogDownloadUrlQuery(
            job_id="job-log-1",
            expires_in_seconds=900,
            elevate=True,
        )
    )
    dl_url = dl.download_url
    assert "download/logs/job-log-1/stdout_stderr.log" in dl_url


def test_notify_log_upload_permissions(hermetic_cqrs_pipeline: tuple[Any, Any]) -> None:
    """Verify prefix validation and tenancy authorization in notify log upload."""
    _, pipeline = hermetic_cqrs_pipeline
    import pytest

    from hexaqueue_core.domain.exceptions import PermissionDeniedError

    # Invalid storage key prefix with elevate=True -> rejected
    with pytest.raises(PermissionDeniedError) as exc_prefix:
        pipeline.execute(
            NotifyLogUploadCompleteCommand(
                job_id="job-log-1",
                storage_key="arbitrary/evil.log",
                elevate=True,
            )
        )
    assert "must start with 'logs/job-log-1/'" in str(exc_prefix.value)

    # Cross-tenant notification without elevate -> rejected
    with pytest.raises(PermissionDeniedError) as exc_tenant:
        pipeline.execute(
            NotifyLogUploadCompleteCommand(
                job_id="job-log-1",
                storage_key="logs/job-log-1/test.log",
                user_id="evil-user",
                elevate=False,
            )
        )
    assert "Permission denied: Job 'job-log-1' not found in active registry" in str(
        exc_tenant.value
    )


def test_logs_permission_and_fallback_paths(
    hermetic_cqrs_pipeline: tuple[Any, Any],
) -> None:
    """Cover non-elevated permission checks and missing-job fallbacks across log handlers."""
    _, pipeline = hermetic_cqrs_pipeline

    with pytest.raises(PermissionDeniedError):
        pipeline.execute(
            GetLogsQuery(job_id="missing-job", user_id="mallory", elevate=False)
        )

    with pytest.raises(PermissionDeniedError):
        pipeline.execute(
            RequestLogUploadUrlCommand(
                job_id="missing-job",
                outcome=TerminalOutcome.COMPLETED,
                size_bytes=128,
                user_id="mallory",
                elevate=False,
            )
        )

    with pytest.raises(PermissionDeniedError):
        pipeline.execute(
            GetJobLogDownloadUrlQuery(
                job_id="missing-job", user_id="mallory", elevate=False
            )
        )

    empty_logs = pipeline.execute(GetLogsQuery(job_id="missing-job", elevate=True))
    assert empty_logs == []


def test_logs_cross_tenant_denied_for_owned_job(
    hermetic_cqrs_pipeline: tuple[Any, Any],
) -> None:
    """Non-elevated non-owners are denied across all four log CQRS handlers."""
    controller, pipeline = hermetic_cqrs_pipeline
    job = JobSpec(
        id="job-owned-alice",
        run_id="run-owned-alice",
        name="owned",
        command="echo hi",
        owner="alice",
    )
    asyncio.run(
        controller.submit_run(
            RunSubmission(
                run_spec=RunSpec(id="run-owned-alice", name="owned", owner="alice"),
                jobs=[job],
            )
        )
    )

    with pytest.raises(PermissionDeniedError, match="not the owner"):
        pipeline.execute(
            GetLogsQuery(job_id="job-owned-alice", user_id="mallory", elevate=False)
        )
    with pytest.raises(PermissionDeniedError, match="not the owner"):
        pipeline.execute(
            RequestLogUploadUrlCommand(
                job_id="job-owned-alice",
                outcome=TerminalOutcome.COMPLETED,
                size_bytes=64,
                user_id="mallory",
                elevate=False,
            )
        )
    with pytest.raises(PermissionDeniedError, match="not the owner"):
        pipeline.execute(
            NotifyLogUploadCompleteCommand(
                job_id="job-owned-alice",
                storage_key="logs/job-owned-alice/out.log",
                user_id="mallory",
                elevate=False,
            )
        )
    with pytest.raises(PermissionDeniedError, match="not the owner"):
        pipeline.execute(
            GetJobLogDownloadUrlQuery(
                job_id="job-owned-alice", user_id="mallory", elevate=False
            )
        )
