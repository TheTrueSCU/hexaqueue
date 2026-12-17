"""Unit tests for auth package exports."""

from hexaqueue_dashboard.adapters import auth


def test_auth_package_exports() -> None:
    """Verify auth package exposes expected public API."""
    assert callable(auth.create_auth_router)
    assert auth.DashboardAuthManager is not None
