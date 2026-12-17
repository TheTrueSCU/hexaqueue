"""Unit tests for DashboardAuthManager and transport helpers."""

from hexaqueue_dashboard.adapters.auth.manager import SESSION_COOKIE_NAME


def test_session_cookie_name_constant() -> None:
    """Verify SESSION_COOKIE_NAME is non-empty."""
    assert SESSION_COOKIE_NAME == "hexaqueue_session"
