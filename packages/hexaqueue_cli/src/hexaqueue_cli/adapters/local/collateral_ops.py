"""Collateral registry and GC operations mixin for LocalClientAdapter."""

from pathlib import Path
from typing import TYPE_CHECKING, Any

from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralGcSettingsStatus,
    CollateralKind,
    CollateralTier,
)
from hexaqueue_core.domain.cqrs import (
    DeleteCollateralCommand,
    EvictExpiredCollateralCommand,
    GetCollateralBundleQuery,
    GetCollateralGcConfigQuery,
    ListCollateralQuery,
    PinCollateralCommand,
    PromoteCollateralCommand,
    PurgeUnusedCollateralCommand,
    PurgeUnusedCollateralResult,
    RegisterCollateralCommand,
    UnpinCollateralCommand,
    UpdateCollateralGcConfigCommand,
)
from hexaqueue_core.domain.exceptions import PermissionDeniedError

if TYPE_CHECKING:
    from hexaqueue_server.adapters.http import HttpCollateralServiceAdapter


class _LocalCollateralMixin:
    """Mixin implementing collateral operations on LocalClientAdapter."""

    if TYPE_CHECKING:
        _is_remote: bool

        def _effective_user(self, user_id: str) -> str:
            raise NotImplementedError

        def _require_session(self) -> Any:
            raise NotImplementedError

        def _require_remote_controller(self) -> Any:
            raise NotImplementedError

        def _require_remote_collateral(self) -> HttpCollateralServiceAdapter:
            raise NotImplementedError

        async def _execute_async(
            self, message: Any, *, user_id: str = "default", elevate: bool = False
        ) -> Any:
            raise NotImplementedError

    async def register_collateral(
        self,
        name: str,
        size_bytes: int,
        checksum_sha256: str,
        tier: CollateralTier = CollateralTier.TEMPORARY,
        kind: CollateralKind = CollateralKind.BUNDLE,
        target_path: str = "",
        ttl_seconds: int | None = None,
        user_id: str = "default",
        elevate: bool = False,
    ) -> CollateralBundle:
        """Register and stage a collateral bundle into CAS storage."""
        if target_path and (
            ".." in name or "/" in name or "\\" in name or Path(name).is_absolute()
        ):
            msg = f"Collateral name '{name}' contains illegal path components."
            raise ValueError(msg)

        checksum = (
            checksum_sha256 if len(checksum_sha256) == 64 else checksum_sha256.zfill(64)
        )

        effective_user = self._effective_user(user_id)
        if self._is_remote and target_path and Path(target_path).is_file():
            content = Path(target_path).read_bytes()
            ctrl = self._require_remote_controller()
            coll = self._require_remote_collateral()
            with (
                ctrl.acting_as(effective_user, elevate),
                coll.acting_as(effective_user, elevate),
            ):
                bundle = await coll.stage_stream(
                    name, content, sha256_checksum=checksum
                )
            if (
                tier == CollateralTier.PERMANENT
                and bundle.tier != CollateralTier.PERMANENT
                and elevate
            ):
                bundle = await self.promote_collateral(
                    bundle.id, user_id=user_id, elevate=elevate
                )
            return bundle

        cmd = RegisterCollateralCommand(
            name=name,
            size_bytes=max(1, size_bytes),
            checksum_sha256=checksum,
            tier=tier,
            kind=kind,
            target_path=target_path,
            ttl_seconds=ttl_seconds,
            user_id=user_id,
            elevate=elevate,
        )
        registered: CollateralBundle = await self._execute_async(
            cmd, user_id=user_id, elevate=elevate
        )
        if not self._is_remote and target_path and Path(target_path).is_file():
            session = self._require_session()
            if session.collateral_service is not None:
                await session.collateral_service.stage_file(
                    registered.id, Path(target_path)
                )
                return await session.collateral_service.process_quarantine(
                    registered.id
                )
        return registered

    async def list_collateral(
        self,
        user_id: str = "default",
        elevate: bool = False,
    ) -> list[CollateralBundle]:
        """List collateral bundles visible to the requesting user."""
        qry = ListCollateralQuery(user_id=user_id, elevate=elevate)
        res: list[CollateralBundle] = await self._execute_async(
            qry, user_id=user_id, elevate=elevate
        )
        return res

    async def get_collateral(
        self,
        collateral_id: str,
        user_id: str = "default",
        elevate: bool = False,
    ) -> CollateralBundle:
        """Retrieve metadata for a single collateral bundle."""
        qry = GetCollateralBundleQuery(
            collateral_id=collateral_id, user_id=user_id, elevate=elevate
        )
        bundle: CollateralBundle = await self._execute_async(
            qry, user_id=user_id, elevate=elevate
        )
        if not elevate and bundle.owner != user_id:
            msg = (
                f"Collateral {collateral_id} belongs to another owner; "
                "explicit administrative elevation (--admin / elevate=true) is required."
            )
            raise PermissionDeniedError(msg)
        return bundle

    async def promote_collateral(
        self,
        collateral_id: str,
        user_id: str = "default",
        elevate: bool = False,
    ) -> CollateralBundle:
        """Promote a TEMPORARY collateral bundle to PERMANENT tier."""
        cmd = PromoteCollateralCommand(
            collateral_id=collateral_id, user_id=user_id, elevate=elevate
        )
        res: CollateralBundle = await self._execute_async(
            cmd, user_id=user_id, elevate=elevate
        )
        return res

    async def pin_collateral(
        self,
        collateral_id: str,
        user_id: str = "default",
        elevate: bool = False,
    ) -> CollateralBundle:
        """Pin a collateral bundle against eviction."""
        cmd = PinCollateralCommand(
            collateral_id=collateral_id, user_id=user_id, elevate=elevate
        )
        res: CollateralBundle = await self._execute_async(
            cmd, user_id=user_id, elevate=elevate
        )
        return res

    async def unpin_collateral(
        self,
        collateral_id: str,
        user_id: str = "default",
        elevate: bool = False,
    ) -> CollateralBundle:
        """Unpin a collateral bundle to permit garbage collection eligibility."""
        cmd = UnpinCollateralCommand(
            collateral_id=collateral_id, user_id=user_id, elevate=elevate
        )
        res: CollateralBundle = await self._execute_async(
            cmd, user_id=user_id, elevate=elevate
        )
        return res

    async def delete_collateral(
        self,
        collateral_id: str,
        user_id: str = "default",
        elevate: bool = False,
    ) -> str:
        """Delete an unused collateral bundle from CAS storage."""
        cmd = DeleteCollateralCommand(
            collateral_id=collateral_id, user_id=user_id, elevate=elevate
        )
        res: str = await self._execute_async(cmd, user_id=user_id, elevate=elevate)
        return res

    async def evict_expired_collateral(
        self,
        max_age_seconds: int | None = None,
        high_watermark_bytes: int | None = None,
        user_id: str = "default",
        elevate: bool = False,
    ) -> list[str]:
        """Trigger garbage collection eviction for expired temporary collateral."""
        cmd = EvictExpiredCollateralCommand(
            max_age_seconds=max_age_seconds,
            high_watermark_bytes=high_watermark_bytes,
            user_id=user_id,
            elevate=elevate,
        )
        res: list[str] = await self._execute_async(
            cmd, user_id=user_id, elevate=elevate
        )
        return res

    async def purge_unused_collateral(
        self,
        dry_run: bool = False,
        all_owners: bool = False,
        target_user_id: str | None = None,
        user_id: str = "default",
        elevate: bool = False,
    ) -> PurgeUnusedCollateralResult:
        """Purge unused TEMPORARY collateral bundles without waiting for TTL expiry."""
        cmd = PurgeUnusedCollateralCommand(
            dry_run=dry_run,
            all_owners=all_owners,
            target_user_id=target_user_id,
            user_id=user_id,
            elevate=elevate,
        )
        res: PurgeUnusedCollateralResult = await self._execute_async(
            cmd, user_id=user_id, elevate=elevate
        )
        return res

    async def get_collateral_gc_config(
        self,
        user_id: str = "default",
        elevate: bool = False,
    ) -> CollateralGcSettingsStatus:
        """Retrieve active CAS collateral GC configuration and drift metadata."""
        qry = GetCollateralGcConfigQuery(user_id=user_id, elevate=elevate)
        res: CollateralGcSettingsStatus = await self._execute_async(
            qry, user_id=user_id, elevate=elevate
        )
        return res

    async def update_collateral_gc_config(
        self,
        *,
        enabled: bool | None = None,
        interval_seconds: float | None = None,
        max_age_seconds: int | None = None,
        clear_max_age: bool = False,
        high_watermark_bytes: int | None = None,
        clear_high_watermark: bool = False,
        user_id: str = "default",
        elevate: bool = False,
    ) -> CollateralGcSettingsStatus:
        """Update, persist, and hot-reconfigure CAS collateral GC settings."""
        cmd = UpdateCollateralGcConfigCommand(
            enabled=enabled,
            interval_seconds=interval_seconds,
            max_age_seconds=max_age_seconds,
            clear_max_age=clear_max_age,
            high_watermark_bytes=high_watermark_bytes,
            clear_high_watermark=clear_high_watermark,
            user_id=user_id,
            elevate=elevate,
        )
        res: CollateralGcSettingsStatus = await self._execute_async(
            cmd, user_id=user_id, elevate=elevate
        )
        return res
