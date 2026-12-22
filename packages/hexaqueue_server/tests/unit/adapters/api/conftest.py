"""Shared pytest fixtures for api presentation unit tests."""

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hexaqueue_collateral.adapters.local import LocalCollateralServiceAdapter
from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.resources import ResourceRequirements
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_core.ports.logging import LogChunk
from hexaqueue_server.adapters.api.app import create_server_app
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.domain.models import RunSubmission
from hexaqueue_server.infra.cqrs import create_hexaqueue_execution_pipeline


@contextmanager
def _build_hermetic_api_client(base_dir: Path) -> Generator[TestClient]:
    """Build a hermetic FastAPI TestClient backed by in-memory/tmp_path adapters."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    collateral_service = LocalCollateralServiceAdapter(base_dir=base_dir / "collateral")
    seed_job = JobSpec(
        id="job-api-1",
        run_id="run-api-seed",
        name="task-api",
        command="echo seed",
        resources=ResourceRequirements(cpus=1, ram_mb=1024),
        tags=["owner:alice"],
    )
    run_spec = RunSpec(id="run-api-seed", name="seed-run", tags=["owner:alice"])
    asyncio.run(
        controller.submit_run(RunSubmission(run_spec=run_spec, jobs=[seed_job]))
    )
    log_store: dict[str, list[LogChunk]] = {
        "job-api-1": [
            LogChunk(
                job_id="job-api-1",
                stream="stdout",
                content="Job starting\n",
                offset=0,
            ),
            LogChunk(
                job_id="job-api-1",
                stream="stdout",
                content="Job finished\n",
                offset=1,
            ),
        ]
    }
    pipeline = create_hexaqueue_execution_pipeline(
        controller=controller,
        log_store=log_store,
        collateral_service=collateral_service,
    )
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("HEXAQUEUE_ALLOW_ANONYMOUS_ADMIN", "1")
    app = create_server_app(pipeline=pipeline)
    try:
        with TestClient(app) as client:
            yield client
    finally:
        monkeypatch.undo()


@pytest.fixture
def hermetic_api_client(tmp_path: Path) -> Generator[TestClient]:
    """Hermetic fixture providing a clean function-scoped FastAPI TestClient."""
    with _build_hermetic_api_client(tmp_path) as client:
        yield client


@pytest.fixture(scope="module")
def hermetic_api_client_module(
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[TestClient]:
    """Module-scoped hermetic TestClient for read-only/independent RBAC matrices."""
    base_dir = tmp_path_factory.mktemp("api_module_client")
    with _build_hermetic_api_client(base_dir) as client:
        yield client
