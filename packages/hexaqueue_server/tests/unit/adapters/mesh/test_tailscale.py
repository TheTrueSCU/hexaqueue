"""Unit tests for TailscaleOAuthKeyAdapter."""

import json

import httpx
import pytest

from hexaqueue_core.adapters.secrets.in_memory import InMemorySecretStoreAdapter
from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_server.adapters.mesh.tailscale import TailscaleOAuthKeyAdapter


def _build_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_tailscale_mint_worker_key_caches_oauth_token() -> None:
    """Verify OAuth token exchange is cached and minted key is single-use ephemeral."""
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/v2/oauth/token":
            body = request.content.decode("utf-8")
            assert "grant_type=client_credentials" in body
            assert "client_id=cid-123" in body
            assert "client_secret=super-secret" in body
            return httpx.Response(
                200,
                json={"access_token": "tok-1", "expires_in": 3600},
            )
        assert request.url.path == "/api/v2/tailnet/example.ts.net/keys"
        assert request.headers["authorization"] == "Bearer tok-1"
        payload = json.loads(request.content.decode("utf-8"))
        create_caps = payload["capabilities"]["devices"]["create"]
        assert create_caps["reusable"] is False
        assert create_caps["ephemeral"] is True
        assert create_caps["preauthorized"] is True
        assert create_caps["tags"] == ["tag:hq-worker"]
        assert payload["expirySeconds"] == 1800
        return httpx.Response(
            200,
            json={
                "id": f"key-{len(calls)}",
                "key": f"tskey-auth-minted-{len(calls)}",
                "expires": "2027-01-01T00:00:00Z",
            },
        )

    store = InMemorySecretStoreAdapter({"secret-ocid": "super-secret"})
    now = 100.0
    async with _build_client(handler) as client:
        adapter = TailscaleOAuthKeyAdapter(
            secret_store=store,
            client_id="cid-123",
            client_secret_ref="secret-ocid",
            tailnet="example.ts.net",
            http_client=client,
            clock=lambda: now,
        )
        k1 = await adapter.mint_worker_key(description="pool-gcp", ttl_seconds=1800)
        k2 = await adapter.mint_worker_key(description="pool-oci", ttl_seconds=1800)

    assert k1.key_id != k2.key_id
    assert k1.ephemeral is True
    assert k1.reusable is False
    assert k1.expires_at is not None
    # Token exchange called only once for two key mints
    assert calls.count(("POST", "/api/v2/oauth/token")) == 1
    assert calls.count(("POST", "/api/v2/tailnet/example.ts.net/keys")) == 2


async def test_tailscale_mint_retries_once_on_401() -> None:
    """Verify a 401 from /keys refreshes the OAuth bearer token and retries once."""
    token_calls = 0
    key_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_calls, key_calls
        if request.url.path == "/api/v2/oauth/token":
            token_calls += 1
            return httpx.Response(
                200,
                json={"access_token": f"tok-{token_calls}", "expires_in": 3600},
            )
        key_calls += 1
        if key_calls == 1:
            return httpx.Response(401, json={"message": "expired"})
        assert request.headers["authorization"] == "Bearer tok-2"
        return httpx.Response(
            200,
            json={"id": "k-retried", "key": "tskey-auth-ok"},
        )

    store = InMemorySecretStoreAdapter(
        {"cid-ocid": "cid-from-vault", "secret-ocid": "sec-from-vault"}
    )
    async with _build_client(handler) as client:
        adapter = TailscaleOAuthKeyAdapter(
            secret_store=store,
            client_id_secret_ref="cid-ocid",
            client_secret_ref="secret-ocid",
            http_client=client,
        )
        minted = await adapter.mint_worker_key()

    assert minted.key_id == "k-retried"
    assert token_calls == 2
    assert key_calls == 2


async def test_tailscale_validation_and_error_paths() -> None:
    """Verify invalid init args, TTL/tag guards, and HTTP errors fail closed."""
    store = InMemorySecretStoreAdapter({"sec": "s"})
    with pytest.raises(ValueError, match="client_id"):
        TailscaleOAuthKeyAdapter(secret_store=store, client_secret_ref="sec")

    def fail_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    async with _build_client(fail_handler) as client:
        adapter = TailscaleOAuthKeyAdapter(
            secret_store=store,
            client_id="cid",
            client_secret_ref="sec",
            http_client=client,
        )
        with pytest.raises(HexaqueueError, match="ttl_seconds"):
            await adapter.mint_worker_key(ttl_seconds=10)
        with pytest.raises(HexaqueueError, match="Invalid Tailscale ACL tags"):
            await adapter.mint_worker_key(tags=("bad-tag",))
        with pytest.raises(HexaqueueError, match="HTTP 500"):
            await adapter.mint_worker_key()


async def test_tailscale_sanitizes_key_description() -> None:
    """Verify colons and invalid characters are stripped from key descriptions."""
    seen_descriptions: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/oauth/token":
            return httpx.Response(
                200,
                json={"access_token": "tok-1", "expires_in": 3600},
            )
        payload = json.loads(request.content.decode("utf-8"))
        seen_descriptions.append(payload["description"])
        return httpx.Response(
            200,
            json={"id": "k-1", "key": "tskey-auth-ok"},
        )

    store = InMemorySecretStoreAdapter({"sec": "s"})
    async with _build_client(handler) as client:
        adapter = TailscaleOAuthKeyAdapter(
            secret_store=store,
            client_id="cid",
            client_secret_ref="sec",
            http_client=client,
        )
        await adapter.mint_worker_key(
            description="hq-scale-up:hq-gcp-worker-pool.us-west4-a"
        )

    assert seen_descriptions == ["hq-scale-up-hq-gcp-worker-pool-us-west4-a"]
