"""Shared test doubles for hexaqueue_server adapter unit tests."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from hexaqueue_core.domain.job import JobSpec


class FakeController:
    """Minimal SchedulerControllerPort stub returning preconfigured jobs."""

    def __init__(self, jobs: list[JobSpec]) -> None:
        self._jobs = jobs

    async def list_jobs(self) -> list[JobSpec]:
        return list(self._jobs)


class FakeContainer:
    """Minimal DI container stub backed by a dict mapping."""

    def __init__(self, mapping: dict[Any, Any]) -> None:
        self._mapping = mapping

    def __contains__(self, key: Any) -> bool:
        return key in self._mapping

    def resolve(self, key: Any) -> Any:
        return self._mapping[key]


class FakeOciSearchClient:
    """In-memory stub for oci.loggingsearch.LogSearchClient."""

    def __init__(self, results: list[Any]) -> None:
        self.calls: list[dict[str, Any]] = []
        self._results = results

    def search_logs(self, *, search_logs_details: Any, limit: int) -> SimpleNamespace:
        self.calls.append({"details": search_logs_details, "limit": limit})
        return SimpleNamespace(data=SimpleNamespace(results=self._results))


class FakeOracleCursor:
    """Minimal DB-API cursor stub returning a canned single row."""

    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self._row = row
        self.closed = False

    def execute(self, _sql: str, _params: tuple[str, str]) -> None:
        return None

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row

    def close(self) -> None:
        self.closed = True


class FakeOracleConn:
    """Minimal DB-API connection stub yielding FakeOracleCursor."""

    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self._row = row
        self.closed = False

    def cursor(self) -> FakeOracleCursor:
        return FakeOracleCursor(self._row)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_controller_cls() -> type[FakeController]:
    """Return FakeController class."""
    return FakeController


@pytest.fixture
def fake_container_cls() -> type[FakeContainer]:
    """Return FakeContainer class."""
    return FakeContainer


@pytest.fixture
def fake_oci_search_client_cls() -> type[FakeOciSearchClient]:
    """Return FakeOciSearchClient class."""
    return FakeOciSearchClient


@pytest.fixture
def fake_oracle_conn_cls() -> type[FakeOracleConn]:
    """Return FakeOracleConn class."""
    return FakeOracleConn
