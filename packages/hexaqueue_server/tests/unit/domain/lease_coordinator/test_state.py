"""Unit tests for shared lease coordinator state base and pool ID normalization."""

from datetime import UTC, datetime, timedelta

from hexaqueue_core.domain.notification import NotificationAlertCategory
from hexaqueue_server.domain.lease_coordinator.state import (
    _CoordinatorBase,
    normalize_pool_ids,
)


def test_normalize_pool_ids_deduplicates_and_preserves_order() -> None:
    result = normalize_pool_ids("pool-b", ["pool-a", " pool-b ", "", "pool-c"])
    assert result == ["pool-a", "pool-b", "pool-c"]


def test_coordinator_base_defaults_and_properties() -> None:
    alerts: list[tuple[NotificationAlertCategory, str]] = []

    def _capture(
        category: NotificationAlertCategory,
        dedup_key: str,
        title: str,
        body: str,
        **_: object,
    ) -> None:
        alerts.append((category, dedup_key))

    base = _CoordinatorBase(pool_id="pool-primary", alert_callback=_capture)
    assert base.pending_count == 0
    assert base.active_lease_count == 0
    assert base.active_worker_count == 0
    assert base.has_autoscaler is False

    base._worker_last_seen["w-recent"] = datetime.now(UTC)
    base._worker_last_seen["w-stale"] = datetime.now(UTC) - timedelta(seconds=120)
    assert base.active_worker_count == 1

    base._emit_alert(
        NotificationAlertCategory.OPS_CRITICAL,
        "dedup-1",
        "Test Alert",
        "Body",
    )
    assert alerts == [(NotificationAlertCategory.OPS_CRITICAL, "dedup-1")]
