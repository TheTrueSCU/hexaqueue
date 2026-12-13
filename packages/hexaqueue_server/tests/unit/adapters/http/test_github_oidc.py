"""Unit tests for HTTP controller GitHub OIDC token acquisition."""

import httpx
import pytest

from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_server.adapters.http.github_oidc import fetch_github_oidc_token


@pytest.mark.asyncio
async def test_fetch_github_oidc_token_success_and_never_uses_github_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify OIDC JWT is fetched from ACTIONS_ID_TOKEN_REQUEST_URL, not GITHUB_TOKEN."""
    monkeypatch.setenv(
        "ACTIONS_ID_TOKEN_REQUEST_URL",
        "https://token.actions.githubusercontent.com/oidc?version=1",
    )
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "oidc-req-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_raw_token_must_never_be_used")
    monkeypatch.delenv("HEXAQUEUE_REQUIRE_GITHUB_OIDC", raising=False)

    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"count": 1, "value": "signed.oidc.jwt"})

    token = await fetch_github_oidc_token(
        audience="hexaqueue",
        transport=httpx.MockTransport(_handler),
    )
    assert token == "signed.oidc.jwt"
    assert len(captured) == 1
    assert "audience=hexaqueue" in str(captured[0].url)
    assert captured[0].headers["Authorization"] == "Bearer oidc-req-secret"


@pytest.mark.asyncio
async def test_fetch_github_oidc_token_required_fails_closed_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify HEXAQUEUE_REQUIRE_GITHUB_OIDC=1 fails closed when OIDC env vars are missing."""
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL", raising=False)
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", raising=False)
    monkeypatch.setenv("HEXAQUEUE_REQUIRE_GITHUB_OIDC", "1")

    with pytest.raises(HexaqueueError, match="GitHub OIDC JWT is required"):
        await fetch_github_oidc_token()
