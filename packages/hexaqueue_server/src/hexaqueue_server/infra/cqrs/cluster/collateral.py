"""CQRS handlers for cluster statistics, fair-share deficit, DLQ, and accounting.

Notes/Architectural Intent:
    Aggregates cluster capacity metrics, executes fair-share tree explainability,
    provides dead-letter queue inspection for unrecoverable failures, and confirms
    collateral registration and project budget settlement.
"""

import contextlib
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

from hexaqueue_collateral.domain.models import IngestionRequest
from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralTier,
)
from hexaqueue_core.domain.cqrs import (
    DeleteCollateralCommand,
    EvictExpiredCollateralCommand,
    FindCollateralByChecksumQuery,
    GetCollateralBundleQuery,
    GetCollateralDownloadUrlQuery,
    ListCollateralQuery,
    PinCollateralCommand,
    PromoteCollateralCommand,
    PurgeUnusedCollateralCommand,
    PurgeUnusedCollateralResult,
    RegisterCollateralCommand,
    UnpinCollateralCommand,
)
from hexaqueue_core.domain.exceptions import HexaqueueError, PermissionDeniedError
from hexaqueue_core.domain.lifecycle import JobState


class _CollateralCqrsMixin:
    if TYPE_CHECKING:
        collateral_service: Any
        controller: Any

        def _authorize(self, *args: Any, **kwargs: Any) -> Any:
            raise NotImplementedError

    """Collateral registry CQRS command/query handlers."""

    @contextlib.contextmanager
    def _acting_as_ctx(
        self, target: Any, user_id: str, elevate: bool
    ) -> Generator[None]:
        """Propagate caller identity/elevation when target supports ``acting_as``."""
        acting_as = getattr(target, "acting_as", None)
        if callable(acting_as):
            with acting_as(user_id, elevate):
                yield
        else:
            yield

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
        with self._acting_as_ctx(
            self.collateral_service, cmd.user_id or "default", False
        ):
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
        with self._acting_as_ctx(self.collateral_service, qry.user_id, qry.elevate):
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
        with self._acting_as_ctx(self.collateral_service, qry.user_id, qry.elevate):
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
        with self._acting_as_ctx(self.collateral_service, qry.user_id, qry.elevate):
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
        with self._acting_as_ctx(self.collateral_service, qry.user_id, qry.elevate):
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
        with self._acting_as_ctx(self.collateral_service, cmd.user_id, cmd.elevate):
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
        with self._acting_as_ctx(self.collateral_service, cmd.user_id, cmd.elevate):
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

        with self._acting_as_ctx(self.collateral_service, cmd.user_id, cmd.elevate):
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

        with self._acting_as_ctx(self.collateral_service, cmd.user_id, cmd.elevate):
            bundles = await self.collateral_service.list_bundles()
        with self._acting_as_ctx(self.controller, cmd.user_id, cmd.elevate):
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
                with self._acting_as_ctx(
                    self.collateral_service, cmd.user_id, cmd.elevate
                ):
                    await self.collateral_service.delete_bundle(bundle.id)

        return PurgeUnusedCollateralResult(
            deleted_ids=deleted_ids,
            deleted_count=len(deleted_ids),
            reclaimed_bytes=reclaimed_bytes,
            skipped_in_use_count=skipped_in_use_count,
            dry_run=cmd.dry_run,
        )
