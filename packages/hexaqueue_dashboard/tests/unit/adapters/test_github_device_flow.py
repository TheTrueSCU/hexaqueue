"""Unit tests for GitHubDeviceFlowClient and HTTPS-only OAuth safeguards."""

from __future__ import annotations

from typing import Any

import pytest

from hexaqueue_dashboard.adapters.github_device_flow import GitHubDeviceFlowClient


def test_github_device_flow_rejects_non_https_urls() -> None:
    """Negative control: plaintext HTTP OAuth/API URLs must be rejected."""
    with pytest.raises(ValueError, match="Only HTTPS URLs"):
        GitHubDeviceFlowClient(
            client_id="gh-client-123",
            device_code_url="http://github.com/login/device/code",
        )
    with pytest.raises(ValueError, match="Only HTTPS URLs"):
        GitHubDeviceFlowClient(
            client_id="gh-client-123",
            token_url="http://github.com/login/oauth/access_token",
        )
    with pytest.raises(ValueError, match="Only HTTPS URLs"):
        GitHubDeviceFlowClient(
            client_id="gh-client-123",
            user_api_url="http://api.github.com/user",
        )


def test_github_device_flow_unconfigured_client() -> None:
    """Unconfigured client reports is_configured=False and refuses start/poll."""
    client = GitHubDeviceFlowClient(client_id="")
    assert client.is_configured is False
    with pytest.raises(RuntimeError, match="not configured"):
        client.start()
    poll = client.poll_and_fetch_user("dev-code")
    assert poll.status == "error"


def test_github_device_flow_start_and_poll_discards_token() -> None:
    """Verify full Device Flow start/poll returns metadata only, never raw tokens."""
    seen_posts: list[tuple[str, dict[str, str]]] = []
    seen_gets: list[tuple[str, dict[str, str]]] = []
    poll_responses: list[dict[str, Any]] = [
        {"error": "authorization_pending"},
        {"error": "slow_down"},
        {"error": "expired_token"},
        {"access_token": "gho_secret_transient_token"},
    ]

    def _fake_post(url: str, data: dict[str, str]) -> dict[str, Any]:
        seen_posts.append((url, data))
        if url.endswith("/login/device/code"):
            return {
                "device_code": "dev-code-abc",
                "user_code": "ABCD-1234",
                "verification_uri": "https://github.com/login/device",
                "expires_in": 900,
                "interval": 5,
            }
        return poll_responses.pop(0)

    def _fake_get(url: str, headers: dict[str, str]) -> dict[str, Any]:
        seen_gets.append((url, headers))
        return {"id": 424242, "login": "octo-operator"}

    client = GitHubDeviceFlowClient(
        client_id="Iv1.testclientid",
        post_form=_fake_post,
        get_json=_fake_get,
    )
    assert client.is_configured is True

    started = client.start()
    assert started.user_code == "ABCD-1234"
    assert started.verification_uri == "https://github.com/login/device"
    assert seen_posts[0][1]["scope"] == "read:user"

    pending = client.poll_and_fetch_user(started.device_code)
    assert pending.status == "authorization_pending"
    assert pending.user is None

    slow = client.poll_and_fetch_user(started.device_code)
    assert slow.status == "slow_down"

    expired = client.poll_and_fetch_user(started.device_code)
    assert expired.status == "expired_token"

    linked = client.poll_and_fetch_user(started.device_code)
    assert linked.status == "linked"
    assert linked.user is not None
    assert linked.user.external_id == "424242"
    assert linked.user.external_login == "octo-operator"
    assert client.provider_name == "github"
    # Raw access token must never appear in serialized result
    dumped = linked.model_dump_json()
    assert "gho_secret_transient_token" not in dumped
    # Bearer header was used strictly transiently for GET /user
    assert seen_gets[0][1]["Authorization"] == "Bearer gho_secret_transient_token"
