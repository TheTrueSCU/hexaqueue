"""Unit tests for auth request/response Pydantic models."""

from hexaqueue_dashboard.adapters.auth.models import LoginRequest


def test_login_request_model() -> None:
    """Verify LoginRequest validates username and password."""
    req = LoginRequest(username="alice", password="secret")
    assert req.username == "alice"
