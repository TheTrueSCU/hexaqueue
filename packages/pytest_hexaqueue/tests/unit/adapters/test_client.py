"""Unit tests for HexaqueueTestDispatchClient and InMemoryTestDispatchClient."""

import httpx
import pytest
from pytest_hexaqueue.adapters.client import (
    HexaqueueTestDispatchClient,
    InMemoryTestDispatchClient,
)
from pytest_hexaqueue.domain.slice import TestRunSession, TestSliceSpec


@pytest.fixture(autouse=True)
def _clear_github_oidc_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep mocked HTTP client unit tests hermetic inside GitHub Actions runners."""
    for key in (
        "ACTIONS_ID_TOKEN_REQUEST_URL",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
        "HEXAQUEUE_GITHUB_OIDC_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.mark.asyncio
async def test_in_memory_client_lifecycle_and_multi_csp() -> None:
    """Test in-memory simulation client with free-tier multi-CSP simulation."""
    client = InMemoryTestDispatchClient(is_free_tier=True)
    assert await client.health_check() is True

    session = TestRunSession(
        session_id="session-test-01",
        total_items=4,
        total_slices=2,
        free_tier=True,
        slices=[
            TestSliceSpec(
                slice_id="s0", slice_index=0, total_slices=2, test_nodeids=["t1", "t2"]
            ),
            TestSliceSpec(
                slice_id="s1", slice_index=1, total_slices=2, test_nodeids=["t3", "t4"]
            ),
        ],
    )

    reports = await client.dispatch_run(session)
    assert len(reports) == 2
    assert reports[0].slice_id == "s0"
    assert reports[0].provider == "OCI"
    assert reports[0].is_free_tier is True
    assert reports[0].passed_count == 2
    assert reports[0].is_success is True

    assert reports[1].slice_id == "s1"
    assert reports[1].provider == "GCP"
    assert reports[1].is_free_tier is True
    assert reports[1].passed_count == 2


@pytest.mark.asyncio
async def test_in_memory_client_failure_injection() -> None:
    """Test in-memory client simulating test failures."""
    client = InMemoryTestDispatchClient(fail_nodeids={"t2"})
    session = TestRunSession(
        session_id="session-test-02",
        total_items=2,
        total_slices=1,
        slices=[
            TestSliceSpec(
                slice_id="s0", slice_index=0, total_slices=1, test_nodeids=["t1", "t2"]
            ),
        ],
    )
    reports = await client.dispatch_run(session)
    assert len(reports) == 1
    assert reports[0].passed_count == 1
    assert reports[0].failed_count == 1
    assert reports[0].is_success is False
    assert "AssertionError" in str(reports[0].outcomes[1].longrepr)


@pytest.mark.asyncio
async def test_in_memory_client_unhealthy() -> None:
    """Test in-memory client when unhealthy raises ConnectionError."""
    client = InMemoryTestDispatchClient(is_healthy=False)
    assert await client.health_check() is False

    session = TestRunSession(session_id="s1", total_items=1, total_slices=1)
    with pytest.raises(ConnectionError, match="unhealthy"):
        await client.dispatch_run(session)


@pytest.mark.asyncio
async def test_http_dispatch_client_offline() -> None:
    """Test that HTTP dispatch client reports offline when server is not running."""
    client = HexaqueueTestDispatchClient(
        server_url="http://127.0.0.1:59999", timeout_seconds=0.1
    )
    is_healthy = await client.health_check()
    assert is_healthy is False

    session = TestRunSession(session_id="s1", total_items=1, total_slices=1)
    with pytest.raises(ConnectionError, match="unreachable"):
        await client.dispatch_run(session)


@pytest.mark.asyncio
async def test_http_dispatch_client_success_mocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test HTTP dispatch client successful health check and run dispatch."""
    import httpx

    class MockAsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "MockAsyncClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def request(
            self, method: str, url: str, **kwargs: object
        ) -> httpx.Response:
            return await self.get(url) if method == "GET" else await self.post(url)

        async def get(self, url: str) -> httpx.Response:
            return httpx.Response(200, json={"status": "healthy"})

        async def post(
            self, url: str, json: dict[str, object] | None = None
        ) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "reports": [
                        {
                            "slice_id": "s0",
                            "slice_index": 0,
                            "worker_id": "w0",
                            "provider": "OCI",
                            "is_free_tier": True,
                            "outcomes": [],
                            "duration_seconds": 0.5,
                        }
                    ]
                },
            )

    monkeypatch.setattr(httpx, "AsyncClient", MockAsyncClient)

    client = HexaqueueTestDispatchClient(server_url="http://mocked-hexaqueue:8000")
    assert await client.health_check() is True

    session = TestRunSession(
        session_id="s1",
        total_items=1,
        total_slices=1,
        slices=[
            TestSliceSpec(
                slice_id="s0", slice_index=0, total_slices=1, test_nodeids=["t1"]
            )
        ],
    )
    reports = await client.dispatch_run(session)
    assert len(reports) == 1
    assert reports[0].slice_id == "s0"
    assert reports[0].worker_id == "w0"
    assert reports[0].provider == "OCI"


@pytest.mark.asyncio
async def test_http_dispatch_client_error_response_mocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test HTTP dispatch client raises ConnectionError on 500 response."""
    import httpx

    class MockAsyncClient500:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "MockAsyncClient500":
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def request(
            self, method: str, url: str, **kwargs: object
        ) -> httpx.Response:
            return await self.post(url)

        async def post(
            self, url: str, json: dict[str, object] | None = None
        ) -> httpx.Response:
            return httpx.Response(500, text="Internal Server Error")

    monkeypatch.setattr(httpx, "AsyncClient", MockAsyncClient500)

    client = HexaqueueTestDispatchClient(server_url="http://mocked-hexaqueue:8000")
    session = TestRunSession(session_id="s1", total_items=1, total_slices=1)
    with pytest.raises(ConnectionError, match="HTTP 500"):
        await client.dispatch_run(session)


@pytest.mark.asyncio
async def test_http_dispatch_client_bearer_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test HTTP dispatch client passes Authorization: Bearer token in headers."""
    import httpx

    captured_headers: list[dict[str, str]] = []

    class MockAsyncClientWithAuth:
        def __init__(self, *args: object, **kwargs: object) -> None:
            if "headers" in kwargs and isinstance(kwargs["headers"], dict):
                captured_headers.append(kwargs["headers"])

        async def __aenter__(self) -> "MockAsyncClientWithAuth":
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def request(
            self, method: str, url: str, **kwargs: object
        ) -> httpx.Response:
            return await self.get(url) if method == "GET" else await self.post(url)

        async def get(self, url: str) -> httpx.Response:
            return httpx.Response(200, json={"status": "ok"})

        async def post(
            self, url: str, json: dict[str, object] | None = None
        ) -> httpx.Response:
            return httpx.Response(200, json={"reports": []})

    monkeypatch.setattr(httpx, "AsyncClient", MockAsyncClientWithAuth)

    client = HexaqueueTestDispatchClient(
        server_url="http://mocked-hexaqueue:8000",
        api_token="test-secret-token",
    )
    is_healthy = await client.health_check()
    assert is_healthy is True

    session = TestRunSession(session_id="s1", total_items=1, total_slices=1)
    reports = await client.dispatch_run(session)
    assert len(reports) == 0

    assert len(captured_headers) == 2
    assert captured_headers[0].get("Authorization") == "Bearer test-secret-token"
    assert captured_headers[1].get("Authorization") == "Bearer test-secret-token"


@pytest.mark.asyncio
async def test_http_dispatch_client_collateral_staging_and_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test HTTP client collateral cache lookup and atomic staging."""
    import httpx

    requests_made: list[tuple[str, str]] = []

    class MockAsyncClientCollateral:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "MockAsyncClientCollateral":
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def request(
            self, method: str, url: str, **kwargs: object
        ) -> httpx.Response:
            return (
                await self.get(url)
                if method == "GET"
                else await self.post(url, **kwargs)
            )

        async def get(self, url: str) -> httpx.Response:
            requests_made.append(("GET", url))
            if "found-sha" in url:
                return httpx.Response(
                    200, json={"id": "col-cached-1", "state": "APPROVED"}
                )
            return httpx.Response(404, json={"detail": "Not found"})

        async def post(self, url: str, **kwargs: object) -> httpx.Response:
            requests_made.append(("POST", url))
            if "fail-stage" in url or "fail-upload" in str(kwargs.get("content")):
                return httpx.Response(500, text="Staging error")
            return httpx.Response(
                201, json={"id": "col-staged-new", "state": "APPROVED"}
            )

    monkeypatch.setattr(httpx, "AsyncClient", MockAsyncClientCollateral)

    client = HexaqueueTestDispatchClient(server_url="http://mocked-hexaqueue:8000")

    # 1. CAS cache hit
    hit_id = await client.find_collateral_by_checksum("found-sha")
    assert hit_id == "col-cached-1"

    cached_upload_id = await client.upload_collateral_bundle(b"dummy", "found-sha")
    assert cached_upload_id == "col-cached-1"

    # 2. CAS miss -> upload to /collateral/stage
    miss_id = await client.find_collateral_by_checksum("missing-sha")
    assert miss_id is None

    new_id = await client.upload_collateral_bundle(b"new-data", "missing-sha")
    assert new_id == "col-staged-new"

    # 3. Failed staging raises ConnectionError
    with pytest.raises(ConnectionError, match="Failed to stage collateral"):
        await client.upload_collateral_bundle(b"fail-upload", "failing-sha")


@pytest.mark.asyncio
async def test_client_cancel_run_async_sync_and_in_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify cancel_run, cancel_run_sync, and InMemoryTestDispatchClient.cancel_run."""
    import httpx

    calls: list[tuple[str, str]] = []

    class MockCancelAsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "MockCancelAsyncClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def request(
            self, method: str, url: str, **kwargs: object
        ) -> httpx.Response:
            return await self.post(url, **kwargs)

        async def post(self, url: str, **kwargs: object) -> httpx.Response:
            calls.append(("ASYNC_POST", url))
            if "fail-sid" in url:
                raise httpx.ConnectError("network down")
            return httpx.Response(202, json={"cancelled": True})

    class MockCancelSyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def __enter__(self) -> "MockCancelSyncClient":
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def close(self) -> None:
            pass

        def request(self, method: str, url: str, **kwargs: object) -> httpx.Response:
            return self.post(url, **kwargs)

        def post(self, url: str, **kwargs: object) -> httpx.Response:
            calls.append(("SYNC_POST", url))
            if "fail-sync" in url:
                raise httpx.ConnectError("sync down")
            return httpx.Response(200, json={"cancelled": True})

    monkeypatch.setattr(httpx, "AsyncClient", MockCancelAsyncClient)
    monkeypatch.setattr(httpx, "Client", MockCancelSyncClient)

    client = HexaqueueTestDispatchClient(
        server_url="http://mocked-hexaqueue:8000", api_token="tok-1"
    )
    ok_async = await client.cancel_run("sess-123")
    fail_async = await client.cancel_run("fail-sid")
    ok_sync = client.cancel_run_sync("sess-456")
    fail_sync = client.cancel_run_sync("fail-sync")

    assert ok_async is True
    assert fail_async is False
    assert ok_sync is True
    assert fail_sync is False
    assert (
        "ASYNC_POST",
        "http://mocked-hexaqueue:8000/v1/test/runs/sess-123/cancel",
    ) in calls
    assert (
        "SYNC_POST",
        "http://mocked-hexaqueue:8000/v1/test/runs/sess-456/cancel",
    ) in calls

    mem = InMemoryTestDispatchClient()
    mem_ok = await mem.cancel_run("mem-sess-1")
    assert mem_ok is True
    assert mem.cancelled_sessions == ["mem-sess-1"]


@pytest.mark.asyncio
async def test_client_sends_github_oidc_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify HexaqueueTestDispatchClient sends X-Hexaqueue-GitHub-OIDC header."""
    captured_headers: list[dict[str, str]] = []

    class MockOidcClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            headers = kwargs.get("headers", {})
            if isinstance(headers, dict):
                captured_headers.append(dict(headers))

        async def __aenter__(self) -> "MockOidcClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def request(
            self, method: str, url: str, **kwargs: object
        ) -> httpx.Response:
            return await self.post(url, **kwargs)

        async def post(self, url: str, **kwargs: object) -> httpx.Response:
            return httpx.Response(200, json={"reports": []})

    monkeypatch.setattr(httpx, "AsyncClient", MockOidcClient)
    monkeypatch.setenv("HEXAQUEUE_GH_ACTOR_ID", "57961660")

    client = HexaqueueTestDispatchClient(
        server_url="http://mocked-hexaqueue:8000",
        github_oidc_token="signed.github.oidc.jwt",
    )
    session = TestRunSession(
        session_id="sess-oidc-1",
        total_items=1,
        total_slices=1,
        slices=[],
    )
    reports = await client.dispatch_run(session)
    assert reports == []
    assert len(captured_headers) == 1
    assert (
        captured_headers[0].get("X-Hexaqueue-GitHub-OIDC") == "signed.github.oidc.jwt"
    )
    assert "X-Hexaqueue-User" not in captured_headers[0]
