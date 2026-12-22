"""Unit tests for cluster statistics, fair-share, DLQ, and collateral CQRS handlers."""

from typing import Any, cast

import pytest

from hexaqueue_core.domain.collateral import CollateralTier
from hexaqueue_core.domain.cqrs import (
    DeleteCollateralCommand,
    GetDeadLetterQueueQuery,
    GetFairShareTreeQuery,
    GetNotificationSettingsQuery,
    GetQueueStatsQuery,
    ListCollateralQuery,
    PromoteCollateralCommand,
    RegisterCollateralCommand,
    SendTestNotificationCommand,
    SettleBudgetCommand,
    SubmitRunCommand,
    UpdateNotificationSettingsCommand,
)
from hexaqueue_core.domain.exceptions import HexaqueueError, PermissionDeniedError
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationRoutingConfig,
)
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_server.infra.cqrs.cluster import ClusterCqrsMixin


def test_collateral_and_budget_commands(
    hermetic_cqrs_pipeline: tuple[Any, Any],
) -> None:
    """Verify RegisterCollateral and SettleBudget handlers."""
    _, pipeline = hermetic_cqrs_pipeline
    col_bundle = pipeline.execute(
        RegisterCollateralCommand(
            name="model.pt",
            checksum_sha256="a" * 64,
            size_bytes=4096,
        )
    )
    assert col_bundle.filename == "model.pt"
    assert col_bundle.sha256_checksum == "a" * 64

    # Short checksum triggering zfill(64)
    col_short = pipeline.execute(
        RegisterCollateralCommand(
            name="weights.bin",
            checksum_sha256="abc",
            size_bytes=1024,
        )
    )
    assert len(col_short.sha256_checksum) == 64
    assert col_short.sha256_checksum == "abc".zfill(64)

    budget_res = pipeline.execute(
        SettleBudgetCommand(project_id="proj-hpc", amount_cents=1500)
    )
    assert budget_res["status"] == "SETTLED"
    assert budget_res["settled_amount_cents"] == 1500


def test_cluster_stats_fairshare_and_dlq_queries(
    hermetic_cqrs_pipeline: tuple[Any, Any],
) -> None:
    """Verify queue stats, fairshare tree, and dead letter queue queries."""
    _, pipeline = hermetic_cqrs_pipeline

    # Queue stats
    stats = pipeline.execute(GetQueueStatsQuery())
    assert stats.active_workers == 0
    assert stats.running_jobs == 0
    assert stats.blocked_jobs == 0

    # Fair-share tree
    tree = pipeline.execute(
        GetFairShareTreeQuery(requesting_user="alice", is_admin=True)
    )
    assert tree.root.id == "root"
    child_ids = [child.id for child in tree.root.children]
    assert "default" in child_ids

    # DLQ query
    dlq_report = pipeline.execute(GetDeadLetterQueueQuery(limit=10))
    assert dlq_report.total_count == 0


def test_collateral_lifecycle_cqrs_handlers(
    hermetic_cqrs_pipeline: tuple[Any, Any],
) -> None:
    """Verify GetCollateralBundle, PinCollateral, UnpinCollateral, and EvictExpired handlers."""
    from hexaqueue_core.domain.cqrs import (
        EvictExpiredCollateralCommand,
        FindCollateralByChecksumQuery,
        GetCollateralBundleQuery,
        PinCollateralCommand,
        UnpinCollateralCommand,
    )

    _, pipeline = hermetic_cqrs_pipeline

    checksum = "b" * 64
    reg_cmd = RegisterCollateralCommand(
        name="dataset.tar.gz",
        checksum_sha256=checksum,
        size_bytes=8192,
    )
    bundle = pipeline.execute(reg_cmd)
    bundle_id = bundle.id

    # 1. Get bundle
    fetched = pipeline.execute(GetCollateralBundleQuery(collateral_id=bundle_id))
    assert fetched.id == bundle_id
    assert fetched.filename == "dataset.tar.gz"

    # 2. Find by checksum (in-flight REGISTERED bundle is returned for dedup)
    found_inflight = pipeline.execute(
        FindCollateralByChecksumQuery(sha256_checksum=checksum)
    )
    assert found_inflight is not None
    assert found_inflight.id == bundle_id
    assert found_inflight.state.value == "REGISTERED"

    # 3. Pin bundle
    pinned = pipeline.execute(PinCollateralCommand(collateral_id=bundle_id))
    assert pinned.active_pin_count == 1

    # 4. Unpin bundle
    unpinned = pipeline.execute(UnpinCollateralCommand(collateral_id=bundle_id))
    assert unpinned.active_pin_count == 0

    # 5. Evict expired
    evicted = pipeline.execute(
        EvictExpiredCollateralCommand(max_age_seconds=10, high_watermark_bytes=1000)
    )
    assert isinstance(evicted, list)


def test_purge_unused_collateral_respects_rbac_pins_and_active_jobs(
    hermetic_cqrs_pipeline: tuple[Any, Any],
) -> None:
    """Verify PurgeUnusedCollateralCommand skips permanent, pinned, and active-job bundles."""
    from hexaqueue_core.domain.collateral import CollateralTier
    from hexaqueue_core.domain.cqrs import (
        ListCollateralQuery,
        PinCollateralCommand,
        PromoteCollateralCommand,
        PurgeUnusedCollateralCommand,
        RegisterCollateralCommand,
        SubmitRunCommand,
    )
    from hexaqueue_core.domain.job import JobSpec
    from hexaqueue_core.domain.run import RunSpec

    _, pipeline = hermetic_cqrs_pipeline

    unused_alice = pipeline.execute(
        RegisterCollateralCommand(
            name="alice-unused.tar.gz",
            checksum_sha256="1" * 64,
            size_bytes=100,
            tier=CollateralTier.TEMPORARY,
            user_id="alice",
        )
    )
    pinned_alice = pipeline.execute(
        RegisterCollateralCommand(
            name="alice-pinned.tar.gz",
            checksum_sha256="2" * 64,
            size_bytes=200,
            tier=CollateralTier.TEMPORARY,
            user_id="alice",
        )
    )
    pipeline.execute(PinCollateralCommand(collateral_id=pinned_alice.id))

    active_alice = pipeline.execute(
        RegisterCollateralCommand(
            name="alice-active.tar.gz",
            checksum_sha256="3" * 64,
            size_bytes=300,
            tier=CollateralTier.TEMPORARY,
            user_id="alice",
        )
    )
    pipeline.execute(
        SubmitRunCommand(
            run_spec=RunSpec(id="purge-run-1", name="purge-test", owner="alice"),
            jobs=[
                JobSpec(
                    id="purge-job-1",
                    run_id="purge-run-1",
                    name="job",
                    command="echo hi",
                    owner="alice",
                    user="alice",
                    collateral_ids=[active_alice.id],
                )
            ],
            user_id="alice",
        )
    )

    perm_alice = pipeline.execute(
        RegisterCollateralCommand(
            name="alice-perm.tar.gz",
            checksum_sha256="4" * 64,
            size_bytes=400,
            tier=CollateralTier.TEMPORARY,
            user_id="alice",
        )
    )
    pipeline.execute(
        PromoteCollateralCommand(
            collateral_id=perm_alice.id, user_id="admin", elevate=True
        )
    )

    unused_bob = pipeline.execute(
        RegisterCollateralCommand(
            name="bob-unused.tar.gz",
            checksum_sha256="5" * 64,
            size_bytes=500,
            tier=CollateralTier.TEMPORARY,
            user_id="bob",
        )
    )

    # Dry-run as alice only sees alice's unused temporary bundle
    dry_res = pipeline.execute(
        PurgeUnusedCollateralCommand(user_id="alice", elevate=False, dry_run=True)
    )
    assert dry_res.dry_run is True
    assert dry_res.deleted_ids == [unused_alice.id]
    assert dry_res.reclaimed_bytes == 100
    assert dry_res.skipped_in_use_count == 2

    # Non-admin purge --all or target_user != self is denied
    with pytest.raises(PermissionDeniedError):
        pipeline.execute(
            PurgeUnusedCollateralCommand(
                user_id="alice", elevate=False, all_owners=True
            )
        )
    with pytest.raises(PermissionDeniedError):
        pipeline.execute(
            PurgeUnusedCollateralCommand(
                user_id="alice", elevate=False, target_user_id="bob"
            )
        )

    # Purge self via target_user_id == user_id works without admin
    alice_res = pipeline.execute(
        PurgeUnusedCollateralCommand(
            user_id="alice", elevate=False, target_user_id="alice", dry_run=False
        )
    )
    assert alice_res.deleted_ids == [unused_alice.id]
    assert alice_res.deleted_count == 1
    assert alice_res.reclaimed_bytes == 100

    # Elevated purge for specific user targets only that user; elevated --all purges remaining
    unused_carol = pipeline.execute(
        RegisterCollateralCommand(
            name="carol-unused.tar.gz",
            checksum_sha256="6" * 64,
            size_bytes=600,
            tier=CollateralTier.TEMPORARY,
            user_id="carol",
        )
    )
    bob_res = pipeline.execute(
        PurgeUnusedCollateralCommand(
            user_id="admin", elevate=True, target_user_id="bob", dry_run=False
        )
    )
    assert bob_res.deleted_ids == [unused_bob.id]
    assert bob_res.reclaimed_bytes == 500

    admin_all_res = pipeline.execute(
        PurgeUnusedCollateralCommand(
            user_id="admin", elevate=True, all_owners=True, dry_run=False
        )
    )
    assert admin_all_res.deleted_ids == [unused_carol.id]
    assert admin_all_res.reclaimed_bytes == 600
    assert admin_all_res.skipped_in_use_count == 2

    remaining_ids = {
        b.id
        for b in pipeline.execute(ListCollateralQuery(user_id="admin", elevate=True))
    }
    assert remaining_ids == {pinned_alice.id, active_alice.id, perm_alice.id}


def test_fairshare_tree_includes_active_job_owners(
    hermetic_cqrs_pipeline: tuple[Any, Any],
) -> None:
    """Verify FairShareTree includes default and distinct job owners from jobs."""
    from hexaqueue_core.domain.cqrs import CancelJobCommand, SubmitRunCommand
    from hexaqueue_core.domain.job import JobSpec
    from hexaqueue_core.domain.run import RunSpec

    _, pipeline = hermetic_cqrs_pipeline
    job = JobSpec(
        id="fs-job-1",
        run_id="fs-run-1",
        name="fs-job",
        command="echo hi",
        owner="rjdw",
        user="rjdw",
    )
    done_job = JobSpec(
        id="fs-job-done",
        run_id="fs-run-1",
        name="fs-job-done",
        command="echo done",
        owner="alice",
        user="alice",
    )
    run = RunSpec(id="fs-run-1", name="fs-test", owner="rjdw")
    _submitted = pipeline.execute(
        SubmitRunCommand(run_spec=run, jobs=[job, done_job], user_id="rjdw")
    )
    assert _submitted.run_id == "fs-run-1"
    pipeline.execute(
        CancelJobCommand(job_id="fs-job-done", user_id="rjdw", elevate=True)
    )

    tree = pipeline.execute(
        GetFairShareTreeQuery(requesting_user="rjdw", is_admin=True)
    )
    children_by_id = {child.id: child for child in tree.root.children}
    assert "default" in children_by_id
    assert "rjdw" in children_by_id
    assert "alice" in children_by_id
    assert children_by_id["rjdw"].raw_usage >= 1.0


def test_fairshare_tree_pool_scoped_personal_team_shared(
    hermetic_cqrs_pipeline: tuple[Any, Any],
) -> None:
    """Verify PERSONAL=0 cost, TEAM nested under team:<id>, SHARED under root (#383)."""
    from hexaqueue_core.domain.cqrs import SubmitRunCommand
    from hexaqueue_core.domain.job import JobSpec
    from hexaqueue_core.domain.run import RunSpec

    _, pipeline = hermetic_cqrs_pipeline
    personal_job = JobSpec(
        id="fs-personal",
        run_id="fs-pools",
        name="personal",
        command="echo p",
        owner="laptop-user",
        user="laptop-user",
        tags=["trust_tier:PERSONAL"],
    )
    team_job = JobSpec(
        id="fs-team",
        run_id="fs-pools",
        name="team",
        command="echo t",
        owner="alice",
        user="alice",
        tags=["team:platform", "trust_tier:TEAM"],
    )
    shared_job = JobSpec(
        id="fs-shared",
        run_id="fs-pools",
        name="shared",
        command="echo s",
        owner="bob",
        user="bob",
    )
    pipeline.execute(
        SubmitRunCommand(
            run_spec=RunSpec(id="fs-pools", name="pools", owner="default"),
            jobs=[personal_job, team_job, shared_job],
            user_id="default",
        )
    )

    tree = pipeline.execute(
        GetFairShareTreeQuery(requesting_user="admin", is_admin=True)
    )
    root_children = {c.id: c for c in tree.root.children}
    # PERSONAL job must not appear as charged usage under root
    assert "laptop-user" not in root_children
    # SHARED job appears directly under root
    assert "bob" in root_children
    assert root_children["bob"].raw_usage >= 1.0
    # TEAM job nests under team:platform -> team:platform:alice (not root -> alice)
    assert "team:platform" in root_children
    team_children = {c.id: c for c in root_children["team:platform"].children}
    assert "team:platform:alice" in team_children
    assert team_children["team:platform:alice"].raw_usage >= 1.0


def test_list_promote_and_delete_collateral_rbac_and_guards(
    hermetic_cqrs_pipeline: tuple[Any, Any],
) -> None:
    """Verify ListCollateralQuery RBAC, PromoteCollateral elevation, and DeleteCollateral guards."""
    _, pipeline = hermetic_cqrs_pipeline

    b_alice = pipeline.execute(
        RegisterCollateralCommand(
            name="alice-temp.bin",
            checksum_sha256="c" * 64,
            size_bytes=1024,
            user_id="alice",
        )
    )
    b_bob = pipeline.execute(
        RegisterCollateralCommand(
            name="bob-temp.bin",
            checksum_sha256="d" * 64,
            size_bytes=2048,
            user_id="bob",
        )
    )

    alice_list = pipeline.execute(ListCollateralQuery(user_id="alice", elevate=False))
    alice_ids = [b.id for b in alice_list]
    assert alice_ids == [b_alice.id]

    admin_list = pipeline.execute(ListCollateralQuery(user_id="admin", elevate=True))
    admin_ids = {b.id for b in admin_list}
    assert {b_alice.id, b_bob.id} <= admin_ids

    # Non-admin cannot promote
    with pytest.raises(PermissionDeniedError):
        pipeline.execute(
            PromoteCollateralCommand(
                collateral_id=b_alice.id, user_id="alice", elevate=False
            )
        )

    promoted = pipeline.execute(
        PromoteCollateralCommand(
            collateral_id=b_alice.id, user_id="admin", elevate=True
        )
    )
    assert promoted.tier == CollateralTier.PERMANENT

    # Non-admin cannot delete PERMANENT collateral even if they own it
    with pytest.raises(PermissionDeniedError):
        pipeline.execute(
            DeleteCollateralCommand(
                collateral_id=b_alice.id, user_id="alice", elevate=False
            )
        )

    # Non-admin cannot delete another owner's collateral
    with pytest.raises(PermissionDeniedError):
        pipeline.execute(
            DeleteCollateralCommand(
                collateral_id=b_bob.id, user_id="alice", elevate=False
            )
        )

    # Active-job guard blocks deleting collateral referenced by a non-terminal job
    active_job = JobSpec(
        id="job-uses-bob",
        run_id="run-uses-bob",
        name="use-bob",
        command="echo ok",
        owner="bob",
        user="bob",
        collateral_ids=[b_bob.id],
    )
    pipeline.execute(
        SubmitRunCommand(
            run_spec=RunSpec(id="run-uses-bob", name="bob-run", owner="bob"),
            jobs=[active_job],
            user_id="bob",
        )
    )
    with pytest.raises(HexaqueueError, match="referenced by active job"):
        pipeline.execute(
            DeleteCollateralCommand(
                collateral_id=b_bob.id, user_id="bob", elevate=False
            )
        )

    # Unused permanent bundle can be deleted by admin
    deleted = pipeline.execute(
        DeleteCollateralCommand(collateral_id=b_alice.id, user_id="admin", elevate=True)
    )
    assert deleted == b_alice.id


@pytest.mark.asyncio
async def test_notification_handlers_delegate_to_remote_controller() -> None:
    """Verify ClusterCQRSService forwards notification operations to remote controller."""
    cfg = NotificationRoutingConfig(ops_critical=["ntfy://remote-ops"])

    class _RemoteStub:
        def __init__(self) -> None:
            self.updated: NotificationRoutingConfig | None = None

        async def get_notification_settings(self) -> NotificationRoutingConfig:
            return cfg

        async def update_notification_settings(
            self, config: NotificationRoutingConfig
        ) -> NotificationRoutingConfig:
            self.updated = config
            return config

        async def send_test_notification(
            self, category: NotificationAlertCategory, message: str | None = None
        ) -> dict[str, object]:
            return {
                "delivered": True,
                "category": category.value,
                "message": message,
                "target_count": 1,
            }

    stub = _RemoteStub()
    svc = ClusterCqrsMixin()
    svc.controller = cast("Any", stub)

    with pytest.raises(PermissionDeniedError):
        await svc.handle_get_notification_settings(
            GetNotificationSettingsQuery(user_id="viewer", elevate=False)
        )

    got = await svc.handle_get_notification_settings(
        GetNotificationSettingsQuery(user_id="admin", elevate=True)
    )
    assert got.ops_critical == ["ntfy://remote-ops"]

    updated = await svc.handle_update_notification_settings(
        UpdateNotificationSettingsCommand(
            user_id="admin",
            elevate=True,
            ops_critical=["ntfy://new-ops"],
            cooldown_seconds=60.0,
        )
    )
    assert stub.updated is not None
    assert updated.ops_critical == ["ntfy://new-ops"]

    test_res = await svc.handle_send_test_notification(
        SendTestNotificationCommand(
            user_id="admin",
            elevate=True,
            category=NotificationAlertCategory.OPS_CRITICAL,
            message="ping",
        )
    )
    assert test_res["delivered"] is True


@pytest.mark.asyncio
async def test_cluster_cqrs_user_notification_preferences() -> None:
    """Verify per-user notification preferences CQRS handlers and scope RBAC."""
    from hexaqueue_core.domain.cqrs import (
        GetUserNotificationPreferencesQuery,
        UpdateUserNotificationPreferencesCommand,
    )
    from hexaqueue_core.domain.notification import (
        NotificationOwnershipScope,
        NotificationTrigger,
    )
    from hexaqueue_core.infra.notification import NotificationDispatcher

    dispatcher = NotificationDispatcher()

    class _LocalStub:
        _dispatcher = dispatcher

    svc = ClusterCqrsMixin()
    svc.controller = cast("Any", _LocalStub())

    # Non-elevated user cannot request ALL scope
    with pytest.raises(PermissionDeniedError):
        await svc.handle_update_user_notification_preferences(
            UpdateUserNotificationPreferencesCommand(
                user_id="alice",
                elevate=False,
                ownership_scope=NotificationOwnershipScope.ALL,
            )
        )

    updated = await svc.handle_update_user_notification_preferences(
        UpdateUserNotificationPreferencesCommand(
            user_id="alice",
            elevate=False,
            enabled=True,
            targets=["ntfy://secret_tok@ntfy.sh/alice"],
            run_triggers=NotificationTrigger.TERMINAL,
            job_triggers=NotificationTrigger.FAILED | NotificationTrigger.PREEMPTED,
            ownership_scope=NotificationOwnershipScope.PROJECT,
            project_ids=["ml-core"],
            owner_ids=["github-actions"],
        )
    )
    assert updated.user_id == "alice"
    assert "secret_tok" not in updated.targets[0]

    fetched = await svc.handle_get_user_notification_preferences(
        GetUserNotificationPreferencesQuery(user_id="alice", elevate=False)
    )
    assert fetched.run_triggers == NotificationTrigger.TERMINAL
    assert fetched.job_triggers == (
        NotificationTrigger.FAILED | NotificationTrigger.PREEMPTED
    )
    assert fetched.project_ids == ["ml-core"]
    assert fetched.owner_ids == ["github-actions"]


@pytest.mark.asyncio
async def test_cluster_cqrs_collateral_gc_config_and_scaling() -> None:
    """Verify collateral GC config get/update and cluster scaling CQRS handlers."""
    from hexaqueue_core.domain.cqrs import (
        GetClusterScalingQuery,
        GetCollateralGcConfigQuery,
        UpdateCollateralGcConfigCommand,
    )
    from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter

    class _DemoSvc(ClusterCqrsMixin):
        def __init__(self) -> None:
            from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter

            self.controller = LocalSchedulerControllerAdapter(
                queue=InMemoryJobQueueAdapter()
            )
            self.collateral_service = None
            self.budget_port = cast("Any", None)

    svc = _DemoSvc()
    cfg = await svc.handle_get_collateral_gc_config(
        GetCollateralGcConfigQuery(user_id="admin", elevate=True)
    )
    assert cfg is not None

    with pytest.raises(PermissionDeniedError):
        await svc.handle_update_collateral_gc_config(
            UpdateCollateralGcConfigCommand(user_id="bob", elevate=False, enabled=True)
        )

    updated = await svc.handle_update_collateral_gc_config(
        UpdateCollateralGcConfigCommand(
            user_id="admin",
            elevate=True,
            enabled=True,
            interval_seconds=120,
            max_age_seconds=3600,
            high_watermark_bytes=1024,
        )
    )
    assert updated.enabled is True
    assert updated.interval_seconds == 120

    cleared = await svc.handle_update_collateral_gc_config(
        UpdateCollateralGcConfigCommand(
            user_id="admin",
            elevate=True,
            clear_max_age=True,
            clear_high_watermark=True,
        )
    )
    assert cleared.max_age_seconds is None
    assert cleared.high_watermark_bytes is None

    scaling = await svc.handle_get_cluster_scaling(
        GetClusterScalingQuery(user_id="admin", elevate=True)
    )
    assert scaling is not None
