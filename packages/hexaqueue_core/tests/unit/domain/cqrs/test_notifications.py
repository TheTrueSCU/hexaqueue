"""Unit tests for notifications CQRS contracts."""

from hexaqueue_core.domain.cqrs.notifications import GetNotificationSettingsQuery


def test_notifications_contract_smoke() -> None:
    """Verify GetNotificationSettingsQuery instantiates cleanly."""
    obj = GetNotificationSettingsQuery()
    assert obj is not None
