"""Unit tests for nicegui_ui snapshot helpers."""

from hexastack_auth.domain.models import Identity

from hexaqueue_dashboard.adapters.nicegui_ui.snapshot import _resolve_is_admin_view


def test_resolve_is_admin_view_non_admin_identity() -> None:
    """Verify _resolve_is_admin_view returns False when identity lacks admin role."""
    ident = Identity(user_id="u1", roles=frozenset({"user"}))
    assert _resolve_is_admin_view(ident, "admin") is False
