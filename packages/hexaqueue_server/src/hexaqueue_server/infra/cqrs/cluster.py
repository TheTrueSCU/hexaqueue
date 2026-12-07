"""CQRS handlers for cluster statistics, fair-share deficit, DLQ, and accounting.

Notes/Architectural Intent:
    Aggregates cluster capacity metrics, executes fair-share tree explainability,
    provides dead-letter queue inspection for unrecoverable failures, and confirms
    collateral registration and project budget settlement.
"""

import time
from typing import Any

from hexastack_core.ports.notification import NotificationPriority

from hexaqueue_collateral.domain.models import IngestionRequest
from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralGcSettingsStatus,
    CollateralTier,
)
from hexaqueue_core.domain.cqrs import (
    ClusterMetricsReport,
    ClusterStatsReport,
    DeadLetterQueueReport,
    DeleteCollateralCommand,
    EvictExpiredCollateralCommand,
    FindCollateralByChecksumQuery,
    GetClusterMetricsQuery,
    GetClusterScalingQuery,
    GetCollateralBundleQuery,
    GetCollateralDownloadUrlQuery,
    GetCollateralGcConfigQuery,
    GetDeadLetterQueueQuery,
    GetFairShareTreeQuery,
    GetNotificationSettingsQuery,
    GetQueueStatsQuery,
    GetUserNotificationPreferencesQuery,
    ListCollateralQuery,
    PinCollateralCommand,
    PromoteCollateralCommand,
    PurgeUnusedCollateralCommand,
    PurgeUnusedCollateralResult,
    ReconcileCapacityCommand,
    RegisterCollateralCommand,
    SendTestNotificationCommand,
    SetClusterIntakeCommand,
    SettleBudgetCommand,
    UnpinCollateralCommand,
    UpdateCollateralGcConfigCommand,
    UpdateNotificationSettingsCommand,
    UpdateUserNotificationPreferencesCommand,
)
from hexaqueue_core.domain.exceptions import HexaqueueError, PermissionDeniedError
from hexaqueue_core.domain.explainability import (
    FairShareTreeReport,
    SchedulerExplainabilityEngine,
)
from hexaqueue_core.domain.fairshare import FairShareNode, FairShareTree
from hexaqueue_core.domain.lifecycle import JobState, TerminalOutcome
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationOwnershipScope,
    NotificationRoutingConfig,
    UserNotificationPreferences,
)
from hexaqueue_core.domain.pool import ClusterScalingSnapshot
from hexaqueue_core.domain.settings import (
    SettingSource,
    SettingsPrecedenceMode,
    resolve_precedence_mode,
)
from hexaqueue_server.adapters.db.analytics import ColumnarAnalyticsAdapter
from hexaqueue_server.domain.config import CollateralGcConfig
from hexaqueue_server.infra.cqrs.common import BaseCqrsService, _extract_job_owner


class ClusterCqrsMixin(BaseCqrsService):
    """Mixin implementing CQRS command and query handlers for cluster-level operations."""

    async def handle_register_collateral(
        self, cmd: RegisterCollateralCommand
    ) -> CollateralBundle:
        """Handle RegisterCollateralCommand.

        Args:
            cmd: Command payload.

        Returns:
            Registered CollateralBundle.
        """
        req = IngestionRequest(
            filename=cmd.name,
            job_id=cmd.user_id,
            owner=cmd.user_id or "default",
            kind=cmd.kind,
            sha256_checksum=cmd.checksum_sha256.lower().strip().zfill(64),
            size_bytes=cmd.size_bytes,
            tier=cmd.tier,
            ttl_seconds=cmd.ttl_seconds,
        )
        desc = await self.collateral_service.register(req)
        return desc.bundle

    async def handle_get_collateral_bundle(
        self, qry: GetCollateralBundleQuery
    ) -> CollateralBundle:
        """Handle GetCollateralBundleQuery.

        Args:
            qry: Query payload.

        Returns:
            CollateralBundle metadata snapshot.
        """
        return await self.collateral_service.get_bundle(qry.collateral_id)

    async def handle_find_collateral_by_checksum(
        self, qry: FindCollateralByChecksumQuery
    ) -> CollateralBundle | None:
        """Handle FindCollateralByChecksumQuery.

        Args:
            qry: Query payload.

        Returns:
            Matching CollateralBundle if present in CAS active storage, or None.
        """
        return await self.collateral_service.find_by_checksum(qry.sha256_checksum)

    async def handle_get_collateral_download_url(
        self, qry: GetCollateralDownloadUrlQuery
    ) -> str:
        """Handle GetCollateralDownloadUrlQuery.

        Args:
            qry: Query payload.

        Returns:
            Preauthenticated direct download URL or verified file URI.
        """
        return await self.collateral_service.get_download_url(qry.collateral_id)

    async def handle_pin_collateral(
        self, cmd: PinCollateralCommand
    ) -> CollateralBundle:
        """Handle PinCollateralCommand.

        Args:
            cmd: Command payload.

        Returns:
            Updated CollateralBundle with incremented active pin count.
        """
        return await self.collateral_service.pin_bundle(cmd.collateral_id)

    async def handle_unpin_collateral(
        self, cmd: UnpinCollateralCommand
    ) -> CollateralBundle:
        """Handle UnpinCollateralCommand.

        Args:
            cmd: Command payload.

        Returns:
            Updated CollateralBundle with decremented active pin count.
        """
        return await self.collateral_service.unpin_bundle(cmd.collateral_id)

    async def handle_evict_expired_collateral(
        self, cmd: EvictExpiredCollateralCommand
    ) -> list[str]:
        """Handle EvictExpiredCollateralCommand.

        Args:
            cmd: Command payload.

        Returns:
            List of evicted collateral bundle IDs.
        """
        return await self.collateral_service.evict_expired(
            max_age_seconds=cmd.max_age_seconds,
            high_watermark_bytes=cmd.high_watermark_bytes,
        )

    async def handle_list_collateral(
        self, qry: ListCollateralQuery
    ) -> list[CollateralBundle]:
        """Handle ListCollateralQuery with RBAC owner scoping.

        Args:
            qry: Query payload containing caller identity and elevation flag.

        Returns:
            List of authorized CollateralBundle instances.

        Notes/Architectural Intent:
            Non-elevated callers see only bundles where ``owner == qry.user_id``.
            Elevated administrators see all collateral across owners.
        """
        if self.collateral_service is None:
            return []
        bundles = await self.collateral_service.list_bundles()
        if qry.elevate:
            return bundles
        return [bundle for bundle in bundles if bundle.owner == qry.user_id]

    async def handle_promote_collateral(
        self, cmd: PromoteCollateralCommand
    ) -> CollateralBundle:
        """Handle PromoteCollateralCommand.

        Args:
            cmd: Command payload specifying target collateral ID and elevation.

        Returns:
            Updated CollateralBundle promoted to PERMANENT tier.

        Raises:
            PermissionDeniedError: If caller lacks explicit admin elevation.
        """
        if not cmd.elevate:
            msg = (
                "Promoting collateral to PERMANENT requires explicit administrative "
                "elevation (--admin / elevate=true)."
            )
            raise PermissionDeniedError(msg)
        return await self.collateral_service.promote_bundle(cmd.collateral_id)

    async def handle_delete_collateral(self, cmd: DeleteCollateralCommand) -> str:
        """Handle DeleteCollateralCommand with RBAC and active-job guards.

        Args:
            cmd: Command payload specifying target collateral ID and caller identity.

        Returns:
            The deleted collateral bundle ID.

        Raises:
            PermissionDeniedError: If caller does not own the bundle or tries to
                delete PERMANENT collateral without admin elevation.
            HexaqueueError: If the bundle is pinned or referenced by active jobs.
        """
        bundle = await self.collateral_service.get_bundle(cmd.collateral_id)
        if not cmd.elevate:
            if bundle.owner != cmd.user_id:
                msg = (
                    f"Collateral {cmd.collateral_id} belongs to another owner; "
                    "explicit administrative elevation (--admin / elevate=true) is required."
                )
                raise PermissionDeniedError(msg)
            if bundle.tier == CollateralTier.PERMANENT:
                msg = (
                    "Deleting PERMANENT collateral requires explicit administrative "
                    "elevation (--admin / elevate=true)."
                )
                raise PermissionDeniedError(msg)

        if bundle.active_pin_count > 0:
            msg = (
                f"Cannot delete collateral {cmd.collateral_id}: "
                f"active_pin_count={bundle.active_pin_count}."
            )
            raise HexaqueueError(msg)

        jobs = await self.controller.list_jobs()
        referencing = [
            job.id
            for job in jobs
            if job.status.state is not JobState.DONE
            and cmd.collateral_id in job.collateral_ids
        ]
        if referencing:
            joined = ", ".join(referencing[:5])
            msg = (
                f"Cannot delete collateral {cmd.collateral_id}: "
                f"referenced by active job(s) {joined}."
            )
            raise HexaqueueError(msg)

        return await self.collateral_service.delete_bundle(cmd.collateral_id)

    async def handle_purge_unused_collateral(
        self, cmd: PurgeUnusedCollateralCommand
    ) -> PurgeUnusedCollateralResult:
        """Handle PurgeUnusedCollateralCommand with strict RBAC and active-usage guards.

        Args:
            cmd: Command payload specifying caller identity, scope, elevation, and dry-run mode.

        Returns:
            ``PurgeUnusedCollateralResult`` summarizing purged/eligible bundles and bytes.

        Raises:
            PermissionDeniedError: If ``all_owners=True`` or ``target_user_id != user_id``
                is requested without explicit administrative elevation.
        """
        if cmd.all_owners and not cmd.elevate:
            msg = (
                "Purging unused collateral across all owners requires explicit "
                "administrative elevation (--admin / elevate=true)."
            )
            raise PermissionDeniedError(msg)
        if (
            cmd.target_user_id is not None
            and cmd.target_user_id != cmd.user_id
            and not cmd.elevate
        ):
            msg = (
                f"Purging unused collateral for user '{cmd.target_user_id}' requires "
                "explicit administrative elevation (--admin / elevate=true)."
            )
            raise PermissionDeniedError(msg)

        target_owner: str | None
        if cmd.all_owners:
            target_owner = None
        elif cmd.target_user_id is not None:
            target_owner = cmd.target_user_id
        else:
            target_owner = cmd.user_id

        bundles = await self.collateral_service.list_bundles()
        jobs = await self.controller.list_jobs()
        active_collateral_ids = {
            cid
            for job in jobs
            if job.status.state is not JobState.DONE
            for cid in job.collateral_ids
        }

        deleted_ids: list[str] = []
        reclaimed_bytes = 0
        skipped_in_use_count = 0

        for bundle in bundles:
            if target_owner is not None and bundle.owner != target_owner:
                continue
            if bundle.tier == CollateralTier.PERMANENT:
                continue
            if bundle.active_pin_count > 0 or bundle.id in active_collateral_ids:
                skipped_in_use_count += 1
                continue
            deleted_ids.append(bundle.id)
            reclaimed_bytes += bundle.size_bytes
            if not cmd.dry_run:
                await self.collateral_service.delete_bundle(bundle.id)

        return PurgeUnusedCollateralResult(
            deleted_ids=deleted_ids,
            deleted_count=len(deleted_ids),
            reclaimed_bytes=reclaimed_bytes,
            skipped_in_use_count=skipped_in_use_count,
            dry_run=cmd.dry_run,
        )

    async def handle_settle_budget(self, cmd: SettleBudgetCommand) -> dict[str, Any]:
        """Handle SettleBudgetCommand.

        Args:
            cmd: Command payload.

        Returns:
            Budget transaction confirmation dictionary.
        """
        if getattr(cmd, "reservation_id", "") and hasattr(self, "budget_port"):
            target_tenant = (
                None
                if getattr(cmd, "elevate", False)
                else (
                    getattr(cmd, "project_id", "")
                    or getattr(cmd, "user_id", "")
                    or None
                )
            )
            await self.budget_port.settle_budget(
                cmd.reservation_id,
                cmd.actual_credits,
                tenant_id=target_tenant,
            )
        return {
            "actor": cmd.user_id,
            "actual_credits": getattr(cmd, "actual_credits", 0.0),
            "project_id": cmd.project_id,
            "reservation_id": getattr(cmd, "reservation_id", ""),
            "settled_amount_cents": cmd.amount_cents,
            "status": "SETTLED",
        }

    async def handle_get_fairshare_tree(
        self, qry: GetFairShareTreeQuery
    ) -> FairShareTreeReport:
        """Handle GetFairShareTreeQuery.

        Args:
            qry: Query payload.

        Returns:
            FairShareTreeReport hierarchy populated with default and active job owners.
        """
        now = time.time()
        tree = FairShareTree()
        tree.add_node(FairShareNode(id="default", parent_id="root", shares=1.0))

        jobs = await self.controller.list_jobs()
        for job in jobs:
            if job.status.state in (JobState.DONE, JobState.CLEANUP):
                continue
            owner = _extract_job_owner(job) or "default"
            if owner == "root":
                owner = "default"
            if tree.get_node(owner) is None:
                tree.add_node(FairShareNode(id=owner, parent_id="root", shares=1.0))
            cpus = max(
                float(getattr(getattr(job, "resources", None), "cpus", 1.0) or 1.0),
                1.0,
            )
            tree.record_usage(owner, cpus, now)

        engine = SchedulerExplainabilityEngine(fairshare_tree=tree)
        return engine.explain_fairshare(current_timestamp=now)

    async def handle_get_queue_stats(
        self, qry: GetQueueStatsQuery
    ) -> ClusterStatsReport:
        """Handle GetQueueStatsQuery.

        Args:
            qry: Query payload.

        Returns:
            Aggregated ClusterStatsReport.
        """
        get_stats = getattr(self.controller, "get_queue_stats", None)
        if callable(get_stats):
            return await get_stats()

        jobs = await self.controller.list_jobs()
        running = sum(1 for j in jobs if j.state == JobState.RUNNING)
        pending = sum(
            1
            for j in jobs
            if j.state in (JobState.PENDING, JobState.PROVISIONING, JobState.SUBMITTED)
        )
        blocked = sum(1 for j in jobs if j.state == JobState.BLOCKED)
        completed = sum(
            1
            for j in jobs
            if j.state == JobState.DONE and j.outcome == TerminalOutcome.COMPLETED
        )
        failed = sum(
            1
            for j in jobs
            if j.state == JobState.DONE
            and j.outcome
            in (
                TerminalOutcome.FAILED,
                TerminalOutcome.CANCELLED,
                TerminalOutcome.TIMED_OUT,
                TerminalOutcome.PREEMPTED,
            )
        )
        run_ids = {j.run_id for j in jobs}

        if self.nodes:
            active_workers = len(self.nodes)
        else:
            list_pulses = getattr(self.controller, "list_node_pulses", None)
            if callable(list_pulses):
                worker_ids = {p.worker_id for p in await list_pulses()}
            else:
                worker_ids = {n.node_id for n in await self.controller.list_nodes()}
            coord = getattr(self.controller, "_lease_coordinator", None)
            if coord is not None and hasattr(coord, "list_active_workers"):
                for reg, _, _ in coord.list_active_workers():
                    worker_ids.add(reg.worker_id)
            active_workers = len(worker_ids)

        return ClusterStatsReport(
            total_runs=len(run_ids),
            total_jobs=len(jobs),
            running_jobs=running,
            pending_jobs=pending,
            blocked_jobs=blocked,
            completed_jobs=completed,
            failed_jobs=failed,
            active_workers=active_workers,
        )

    async def handle_get_dead_letters(
        self, qry: GetDeadLetterQueueQuery
    ) -> DeadLetterQueueReport:
        """Handle GetDeadLetterQueueQuery.

        Args:
            qry: Query payload.

        Returns:
            DeadLetterQueueReport summarizing dead-lettered failure records.
        """
        records = await self.controller.list_dead_letters(limit=qry.limit)
        return DeadLetterQueueReport(records=records, total_count=len(records))

    async def handle_get_cluster_metrics(
        self, qry: GetClusterMetricsQuery
    ) -> ClusterMetricsReport | bytes:
        """Handle GetClusterMetricsQuery using zero-copy columnar projections.

        Args:
            qry: Query payload specifying window and format.

        Returns:
            ClusterMetricsReport or binary columnar bytes.
        """
        jobs = await self.controller.list_jobs()
        nodes = self.nodes if self.nodes else []
        dlq_records = (
            await self.controller.list_dead_letters()
            if hasattr(self.controller, "list_dead_letters")
            else []
        )
        analytics = ColumnarAnalyticsAdapter()
        return analytics.project_cluster_metrics(
            qry, nodes=nodes, jobs=jobs, dlq_records=dlq_records
        )

    async def handle_get_cluster_scaling(
        self, qry: GetClusterScalingQuery
    ) -> ClusterScalingSnapshot:
        """Handle GetClusterScalingQuery using cached coordinator scaling state.

        Args:
            qry: Query payload.

        Returns:
            ClusterScalingSnapshot with pool state, autoscaler decision, and circuit.
        """
        _ = qry
        get_scaling = getattr(self.controller, "get_cluster_scaling", None)
        if callable(get_scaling):
            return await get_scaling()
        coord = getattr(self.controller, "_lease_coordinator", None)
        if coord is not None and hasattr(coord, "get_scaling_snapshot"):
            return await coord.get_scaling_snapshot()
        return ClusterScalingSnapshot(scaling_status="IDLE")

    async def handle_reconcile_capacity(
        self, cmd: ReconcileCapacityCommand
    ) -> ClusterScalingSnapshot:
        """Handle ReconcileCapacityCommand (requires operator or admin elevation).

        Args:
            cmd: Command payload.

        Returns:
            Updated ClusterScalingSnapshot after reconciliation.

        Raises:
            PermissionDeniedError: If caller lacks operator/admin elevation.
        """
        if not cmd.elevate:
            msg = "Permission denied: Reconciling cluster capacity requires operator or admin elevation."
            raise PermissionDeniedError(msg)
        reconcile_fn = getattr(self.controller, "reconcile_capacity", None)
        if callable(reconcile_fn):
            return await reconcile_fn()
        coord = getattr(self.controller, "_lease_coordinator", None)
        if coord is not None and hasattr(coord, "reconcile_capacity"):
            await coord.reconcile_capacity()
            if hasattr(coord, "get_scaling_snapshot"):
                return await coord.get_scaling_snapshot()
        return ClusterScalingSnapshot(scaling_status="IDLE")

    async def handle_set_cluster_intake(
        self, cmd: SetClusterIntakeCommand
    ) -> ClusterScalingSnapshot:
        """Handle SetClusterIntakeCommand (requires operator or admin elevation).

        Args:
            cmd: Command payload with ``accepting_jobs`` and optional ``reason``.

        Returns:
            Updated ClusterScalingSnapshot reflecting the new intake state.

        Raises:
            PermissionDeniedError: If caller lacks operator/admin elevation.
        """
        if not cmd.elevate:
            msg = "Permission denied: Toggling cluster intake requires operator or admin elevation."
            raise PermissionDeniedError(msg)
        set_intake = getattr(self.controller, "set_intake_state", None)
        if callable(set_intake):
            snap = await set_intake(cmd.accepting_jobs, reason=cmd.reason)
        else:
            coord = getattr(self.controller, "_lease_coordinator", None)
            if coord is not None and hasattr(coord, "set_intake_state"):
                coord.set_intake_state(cmd.accepting_jobs, reason=cmd.reason)
                snap = (
                    await coord.get_scaling_snapshot()
                    if hasattr(coord, "get_scaling_snapshot")
                    else ClusterScalingSnapshot(
                        accepting_jobs=cmd.accepting_jobs,
                        intake_pause_reason=None if cmd.accepting_jobs else cmd.reason,
                        scaling_status="IDLE",
                    )
                )
            else:
                snap = ClusterScalingSnapshot(
                    accepting_jobs=cmd.accepting_jobs,
                    intake_pause_reason=None if cmd.accepting_jobs else cmd.reason,
                    scaling_status="IDLE",
                )
        dispatcher = getattr(self.controller, "_dispatcher", None)
        if dispatcher is not None and hasattr(dispatcher, "async_dispatch_ops_alert"):
            state_label = "Resumed" if cmd.accepting_jobs else "Paused"
            body = (
                f"Cluster job intake {state_label.lower()} by {cmd.user_id}."
                if cmd.accepting_jobs
                else f"Cluster job intake paused by {cmd.user_id}: {cmd.reason or 'maintenance'}"
            )
            await dispatcher.async_dispatch_ops_alert(
                NotificationAlertCategory.OPS_INFO,
                f"intake:{state_label.lower()}",
                f"[Hexaqueue] Cluster Intake {state_label}",
                body,
                priority=NotificationPriority.NORMAL,
                tags=["intake", "ops_info", "hexaqueue"],
            )
        return snap

    async def handle_get_notification_settings(
        self, qry: GetNotificationSettingsQuery
    ) -> NotificationRoutingConfig:
        """Return active notification routing settings with secret tokens masked."""
        if not qry.elevate:
            msg = "Permission denied: Reading notification settings requires operator or admin elevation."
            raise PermissionDeniedError(msg)
        remote_get = getattr(self.controller, "get_notification_settings", None)
        if callable(remote_get):
            return await remote_get()
        dispatcher = getattr(self.controller, "_dispatcher", None)
        if dispatcher is not None and hasattr(dispatcher, "routing"):
            return dispatcher.routing.masked()
        return NotificationRoutingConfig.from_env().masked()

    async def handle_update_notification_settings(
        self, cmd: UpdateNotificationSettingsCommand
    ) -> NotificationRoutingConfig:
        """Update live NotificationDispatcher routing configuration (operator/admin only)."""
        if not cmd.elevate:
            msg = "Permission denied: Updating notification settings requires operator or admin elevation."
            raise PermissionDeniedError(msg)
        new_routing = NotificationRoutingConfig(
            ops_critical=list(cmd.ops_critical),
            ops_info=list(cmd.ops_info),
            budget=list(cmd.budget),
            runs_default=list(cmd.runs_default),
            cooldown_seconds=cmd.cooldown_seconds,
            run_triggers=cmd.run_triggers,
            job_triggers=cmd.job_triggers,
            ops_info_enabled=cmd.ops_info_enabled,
        )
        remote_update = getattr(self.controller, "update_notification_settings", None)
        if callable(remote_update):
            return await remote_update(new_routing)
        dispatcher = getattr(self.controller, "_dispatcher", None)
        if dispatcher is not None and hasattr(dispatcher, "update_routing"):
            dispatcher.update_routing(new_routing)
        return new_routing.masked()

    async def handle_get_user_notification_preferences(
        self, qry: GetUserNotificationPreferencesQuery
    ) -> UserNotificationPreferences:
        """Return personal notification filter preferences for ``qry.user_id`` (secrets masked)."""
        remote_get = getattr(self.controller, "get_user_notification_preferences", None)
        if callable(remote_get):
            return await remote_get()
        dispatcher = getattr(self.controller, "_dispatcher", None)
        if dispatcher is not None and hasattr(dispatcher, "get_user_preferences"):
            existing = dispatcher.get_user_preferences(qry.user_id)
            if existing is not None:
                return existing.masked()
        return UserNotificationPreferences(user_id=qry.user_id)

    async def handle_update_user_notification_preferences(
        self, cmd: UpdateUserNotificationPreferencesCommand
    ) -> UserNotificationPreferences:
        """Update personal notification filter preferences for ``cmd.user_id``."""
        if cmd.ownership_scope == NotificationOwnershipScope.ALL and not cmd.elevate:
            msg = "Permission denied: Cluster-wide 'all' notification scope requires operator or admin elevation."
            raise PermissionDeniedError(msg)
        prefs = UserNotificationPreferences(
            user_id=cmd.user_id,
            enabled=cmd.enabled,
            targets=list(cmd.targets),
            run_triggers=cmd.run_triggers,
            job_triggers=cmd.job_triggers,
            ownership_scope=cmd.ownership_scope,
            project_ids=list(cmd.project_ids),
            owner_ids=list(cmd.owner_ids),
        )
        remote_update = getattr(
            self.controller, "update_user_notification_preferences", None
        )
        if callable(remote_update):
            return await remote_update(prefs)
        dispatcher = getattr(self.controller, "_dispatcher", None)
        if dispatcher is not None and hasattr(dispatcher, "set_user_preferences"):
            dispatcher.set_user_preferences(prefs)
        return prefs.masked()

    async def handle_send_test_notification(
        self, cmd: SendTestNotificationCommand
    ) -> dict[str, object]:
        """Dispatch a synthetic test notification to verify Apprise channel delivery."""
        if not cmd.elevate:
            msg = "Permission denied: Sending test notifications requires operator or admin elevation."
            raise PermissionDeniedError(msg)
        remote_test = getattr(self.controller, "send_test_notification", None)
        if callable(remote_test):
            return await remote_test(cmd.category, cmd.message)
        dispatcher = getattr(self.controller, "_dispatcher", None)
        if dispatcher is None or not hasattr(dispatcher, "notification_port"):
            return {
                "delivered": False,
                "category": cmd.category.value,
                "target_count": 0,
            }
        port = dispatcher.notification_port
        targets = dispatcher.routing.targets_for_category(cmd.category)
        if port is None or not targets:
            return {
                "delivered": False,
                "category": cmd.category.value,
                "target_count": len(targets),
            }
        body = (
            cmd.message
            or f"Test notification for category '{cmd.category.value}' triggered by {cmd.user_id}."
        )
        delivered = bool(
            port.notify(
                title=f"[Hexaqueue] Test Notification ({cmd.category.value})",
                body=body,
                priority=NotificationPriority.NORMAL,
                tags=["test", cmd.category.value, "hexaqueue"],
                targets=targets,
            )
        )
        return {
            "delivered": delivered,
            "category": cmd.category.value,
            "target_count": len(targets),
        }

    async def handle_get_collateral_gc_config(
        self, qry: GetCollateralGcConfigQuery
    ) -> CollateralGcSettingsStatus:
        """Retrieve active CAS collateral GC settings and source/drift metadata."""
        _ = qry
        remote_get = getattr(self.controller, "get_collateral_gc_config", None)
        if callable(remote_get):
            return await remote_get()
        cfg = getattr(self, "_local_collateral_gc_config", None)
        if cfg is None:
            cfg = CollateralGcConfig.from_env()
        return CollateralGcSettingsStatus(
            enabled=cfg.enabled,
            interval_seconds=cfg.interval_seconds,
            max_age_seconds=cfg.max_age_seconds,
            high_watermark_bytes=cfg.high_watermark_bytes,
            runner_active=False,
            source=SettingSource.ENV,
            precedence=resolve_precedence_mode(),
        )

    async def handle_update_collateral_gc_config(
        self, cmd: UpdateCollateralGcConfigCommand
    ) -> CollateralGcSettingsStatus:
        """Update and persist CAS collateral GC configuration (admin only)."""
        if not cmd.elevate:
            msg = "Permission denied: Updating collateral GC settings requires administrative elevation."
            raise PermissionDeniedError(msg)
        payload: dict[str, Any] = {}
        if cmd.enabled is not None:
            payload["enabled"] = cmd.enabled
        if cmd.interval_seconds is not None:
            payload["interval_seconds"] = cmd.interval_seconds
        if cmd.clear_max_age:
            payload["clear_max_age"] = True
        elif cmd.max_age_seconds is not None:
            payload["max_age_seconds"] = cmd.max_age_seconds
        if cmd.clear_high_watermark:
            payload["clear_high_watermark"] = True
        elif cmd.high_watermark_bytes is not None:
            payload["high_watermark_bytes"] = cmd.high_watermark_bytes

        remote_update = getattr(self.controller, "update_collateral_gc_config", None)
        if callable(remote_update):
            return await remote_update(payload)

        current: CollateralGcConfig = (
            getattr(self, "_local_collateral_gc_config", None)
            or CollateralGcConfig.from_env()
        )
        new_cfg = CollateralGcConfig(
            enabled=current.enabled if cmd.enabled is None else cmd.enabled,
            interval_seconds=(
                current.interval_seconds
                if cmd.interval_seconds is None
                else cmd.interval_seconds
            ),
            max_age_seconds=(
                None
                if cmd.clear_max_age
                else (
                    cmd.max_age_seconds
                    if cmd.max_age_seconds is not None
                    else current.max_age_seconds
                )
            ),
            high_watermark_bytes=(
                None
                if cmd.clear_high_watermark
                else (
                    cmd.high_watermark_bytes
                    if cmd.high_watermark_bytes is not None
                    else current.high_watermark_bytes
                )
            ),
        )
        self._local_collateral_gc_config = new_cfg
        return CollateralGcSettingsStatus(
            enabled=new_cfg.enabled,
            interval_seconds=new_cfg.interval_seconds,
            max_age_seconds=new_cfg.max_age_seconds,
            high_watermark_bytes=new_cfg.high_watermark_bytes,
            runner_active=False,
            source=SettingSource.PERSISTED,
            precedence=SettingsPrecedenceMode.PERSISTED_WINS,
            has_persisted_override=True,
            updated_by=cmd.user_id,
        )


__all__ = [
    "ClusterCqrsMixin",
]
