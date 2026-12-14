"""Unit tests for pytest-hexaqueue GitHub OIDC token acquisition."""

import httpx
import pytest
from pytest_hexaqueue.adapters.github_oidc import fetch_github_oidc_token


@pytest.mark.asyncio
async def test_pytest_fetch_github_oidc_token_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify pytest-hexaqueue fetches OIDC JWT from ACTIONS_ID_TOKEN_REQUEST_URL."""
    monkeypatch.setenv(
        "ACTIONS_ID_TOKEN_REQUEST_URL",
        "https://token.actions.githubusercontent.com/oidc",
    )
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "oidc-req-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_raw_token_must_never_be_used")

    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"value": "pytest.oidc.jwt"})

    token = await fetch_github_oidc_token(
        audience="hexaqueue",
        transport=httpx.MockTransport(_handler),
    )
    assert token == "pytest.oidc.jwt"
    assert len(captured) == 1
    assert "audience=hexaqueue" in str(captured[0].url)
    assert captured[0].headers["Authorization"] == "Bearer oidc-req-secret"


@pytest.mark.asyncio
async def test_pytest_fetch_github_oidc_token_fails_closed_when_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify require_oidc=True raises ConnectionError when OIDC env vars are unset."""
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL", raising=False)
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", raising=False)
    monkeypatch.setenv("HEXAQUEUE_REQUIRE_GITHUB_OIDC", "1")

    with pytest.raises(ConnectionError, match="GitHub OIDC JWT is required"):
        await fetch_github_oidc_token()
