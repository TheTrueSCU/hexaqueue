"""Local filesystem collateral staging and ingestion service adapter.

Notes/Architectural Intent:
    Implements full direct-to-disk staging, incremental SHA256 checksum
    verification, Content-Addressable Storage (CAS) deduplication, active
    job reference pinning, and least-recently-used (LRU) garbage collection eviction
    at ~/.hexaqueue/collateral/active/<sha256>/<filename>.
"""

import hashlib
import inspect
import json
import logging
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO
from uuid import uuid4

from hexaqueue_collateral.domain.models import IngestionRequest, StagedUploadDescriptor
from hexaqueue_collateral.ports.service import CollateralServicePort
from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralKind,
    CollateralState,
    CollateralTier,
    can_transition_collateral,
)
from hexaqueue_core.domain.exceptions import (
    ChecksumMismatchError,
    HexaqueueError,
)
from hexaqueue_core.ports.security import SecurityQuarantinePort
from hexaqueue_core.ports.storage import PresignedStoragePort

logger = logging.getLogger(__name__)


class LocalCollateralServiceAdapter(CollateralServicePort):
    """Local filesystem implementation of CollateralServicePort with CAS caching."""

    def __init__(
        self,
        base_dir: str | Path | None = None,
        security_port: SecurityQuarantinePort | None = None,
        storage_port: PresignedStoragePort | None = None,
        metadata_store: Any = None,
        *,
        reconcile_remote_objects: bool = True,
    ) -> None:
        """Initialize local collateral service with storage directories.

        Args:
            base_dir: Base directory for collateral storage (defaults to ~/.hexaqueue/collateral).
            security_port: Optional security scanner port (defaults to NoOp if None).
            storage_port: Optional presigned storage port for upload link vending.
            metadata_store: Optional durable metadata repository (e.g. SchedulerStoragePort
                backed by Oracle ADB, SQLite, or in-memory test oracle) providing
                ``record_collateral``, ``list_collateral``, and ``delete_collateral``.
            reconcile_remote_objects: Whether startup hydration scans ``storage_port``
                for unrecorded ``collateral/<sha>/<filename>`` objects.
        """
        self._base_dir = (
            Path(base_dir) if base_dir else Path.home() / ".hexaqueue" / "collateral"
        )
        self._staging_dir = self._base_dir / "staging"
        self._active_dir = self._base_dir / "active"
        self._quarantine_dir = self._base_dir / "quarantine"

        self._base_dir.mkdir(parents=True, exist_ok=True)
        self._staging_dir.mkdir(exist_ok=True)
        self._active_dir.mkdir(exist_ok=True)
        self._quarantine_dir.mkdir(exist_ok=True)

        self._security_port = security_port
        self._storage_port = storage_port
        self._metadata_store = metadata_store
        self._reconcile_remote_objects = reconcile_remote_objects
        self._hydrated = False
        self._bundles: dict[str, CollateralBundle] = {}

    @staticmethod
    def _sidecar_path(active_file: Path) -> Path:
        """Return the sidecar metadata path for a CAS artifact."""
        return active_file.with_name(f"{active_file.name}.meta.json")

    def _write_cas_sidecar(self, bundle: CollateralBundle) -> None:
        """Best-effort atomic sidecar write preserving owner, job_id, and timestamps."""
        if bundle.state != CollateralState.APPROVED or not bundle.active_uri:
            return
        active_file = Path(bundle.active_uri)
        if not active_file.parent.is_dir():
            return
        payload = {
            "id": bundle.id,
            "job_id": bundle.job_id,
            "owner": bundle.owner,
            "filename": bundle.filename,
            "sha256_checksum": bundle.sha256_checksum,
            "kind": str(bundle.kind),
            "tier": str(bundle.tier),
            "ttl_seconds": bundle.ttl_seconds,
            "created_at": bundle.created_at.isoformat(),
            "updated_at": bundle.updated_at.isoformat(),
            "last_accessed_at": bundle.last_accessed_at.isoformat(),
        }
        sidecar = self._sidecar_path(active_file)
        tmp_path = sidecar.with_suffix(".json.tmp")
        try:
            tmp_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
            tmp_path.replace(sidecar)
        except OSError:
            tmp_path.unlink(missing_ok=True)

    def _build_bundle_from_disk(self, active_file: Path, sha: str) -> CollateralBundle:
        """Build a CollateralBundle from sidecar metadata or file mtime fallback."""
        stat = active_file.stat()
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=UTC)
        meta = self._read_cas_sidecar(active_file)
        kind, tier, ttl_seconds = self._coerce_kind_tier_ttl(meta)
        return CollateralBundle(
            id=str(meta.get("id") or f"cas-{sha[:12]}"),
            job_id=str(meta.get("job_id") or "cas-discovered"),
            owner=str(meta.get("owner") or "default"),
            filename=str(meta.get("filename") or active_file.name),
            size_bytes=stat.st_size,
            sha256_checksum=sha,
            kind=kind,
            tier=tier,
            state=CollateralState.APPROVED,
            staging_uri=str(active_file),
            active_uri=str(active_file),
            ttl_seconds=ttl_seconds,
            created_at=self._parse_iso_dt(meta.get("created_at"), mtime),
            updated_at=self._parse_iso_dt(meta.get("updated_at"), mtime),
            last_accessed_at=self._parse_iso_dt(meta.get("last_accessed_at"), mtime),
        )

    async def _persist_bundle(self, bundle: CollateralBundle) -> None:
        """Persist bundle to in-memory map, CAS sidecar, and durable metadata store."""
        self._bundles[bundle.id] = bundle
        self._write_cas_sidecar(bundle)
        record_fn = getattr(self._metadata_store, "record_collateral", None)
        if callable(record_fn):
            res = record_fn(bundle)
            if inspect.isawaitable(res):
                await res

    async def _delete_persisted_bundle(self, collateral_id: str) -> None:
        """Remove bundle from in-memory map and durable metadata store if configured."""
        self._bundles.pop(collateral_id, None)
        delete_fn = getattr(self._metadata_store, "delete_collateral", None)
        if callable(delete_fn):
            res = delete_fn(collateral_id)
            if inspect.isawaitable(res):
                await res

    def _scan_active_cas_directory(
        self, known_shas: set[str]
    ) -> list[CollateralBundle]:
        """Discover pre-existing CAS artifacts under active/<sha256>/<filename>."""
        discovered: list[CollateralBundle] = []
        if not self._active_dir.is_dir():
            return discovered
        for sha_dir in sorted(self._active_dir.iterdir()):
            if not sha_dir.is_dir():
                continue
            sha = sha_dir.name.lower().strip()
            if len(sha) != 64 or sha in known_shas:
                continue
            files = [
                f
                for f in sha_dir.iterdir()
                if f.is_file() and not f.name.endswith(".meta.json")
            ]
            if not files:
                continue
            active_file = files[0]
            bundle = self._build_bundle_from_disk(active_file, sha)
            discovered.append(bundle)
            known_shas.add(sha)
        return discovered

    @staticmethod
    def _parse_iso_dt(raw: Any, fallback: datetime) -> datetime:
        """Parse an ISO-8601 timestamp string or datetime into UTC."""
        if isinstance(raw, datetime):
            return raw if raw.tzinfo else raw.replace(tzinfo=UTC)
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
                return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
            except ValueError:
                return fallback
        return fallback

    def _read_cas_sidecar(self, active_file: Path) -> dict[str, Any]:
        """Load sidecar metadata dict if present and valid JSON."""
        sidecar = self._sidecar_path(active_file)
        if not sidecar.is_file():
            return {}
        try:
            loaded = json.loads(sidecar.read_text(encoding="utf-8"))
            return loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            return {}

    async def _delete_remote_object(self, bundle: CollateralBundle) -> None:
        """Best-effort delete of the promoted CAS object from remote storage."""
        delete_obj_fn = getattr(self._storage_port, "delete_object", None)
        if not callable(delete_obj_fn):
            return
        safe_filename = Path(bundle.filename).name
        remote_key = f"collateral/{bundle.sha256_checksum}/{safe_filename}"
        try:
            res = delete_obj_fn(remote_key)
            if inspect.isawaitable(res):
                await res
        except Exception as exc:
            logger.warning(
                "Failed to delete remote collateral object %s: %s", remote_key, exc
            )

    @staticmethod
    def _coerce_kind_tier_ttl(
        meta: dict[str, Any],
    ) -> tuple[CollateralKind, CollateralTier, int | None]:
        """Parse optional kind, tier, and positive TTL fields from sidecar metadata."""
        kind_raw = meta.get("kind")
        tier_raw = meta.get("tier")
        try:
            kind = CollateralKind(kind_raw) if kind_raw else CollateralKind.BUNDLE
        except ValueError:
            kind = CollateralKind.BUNDLE
        try:
            tier = CollateralTier(tier_raw) if tier_raw else CollateralTier.TEMPORARY
        except ValueError:
            tier = CollateralTier.TEMPORARY
        ttl_raw = meta.get("ttl_seconds")
        ttl_seconds = int(ttl_raw) if isinstance(ttl_raw, int) and ttl_raw > 0 else None
        return kind, tier, ttl_seconds

    def _build_remote_bundle(
        self,
        obj: Any,
        clean_sha: str,
        fname: str,
        now_utc: datetime,
    ) -> CollateralBundle | None:
        """Build a CollateralBundle for an unrecorded remote CAS object, or None if already known."""
        active_target = self._active_dir / clean_sha / fname
        meta = self._read_cas_sidecar(active_target)
        cid = str(meta.get("id") or f"cas-{clean_sha[:12]}")
        if cid in self._bundles:
            return None
        is_dict = isinstance(obj, dict)
        size_val = int(obj.get("size_bytes", 0)) if is_dict else 0
        created_fallback = (
            self._parse_iso_dt(obj.get("time_created"), now_utc) if is_dict else now_utc
        )
        modified_fallback = (
            self._parse_iso_dt(obj.get("time_modified"), created_fallback)
            if is_dict
            else created_fallback
        )
        kind, tier, ttl_seconds = self._coerce_kind_tier_ttl(meta)
        return CollateralBundle(
            id=cid,
            job_id=str(meta.get("job_id") or "cas-discovered"),
            owner=str(meta.get("owner") or "default"),
            filename=str(meta.get("filename") or fname),
            size_bytes=max(0, size_val),
            sha256_checksum=clean_sha,
            kind=kind,
            tier=tier,
            state=CollateralState.APPROVED,
            staging_uri=str(active_target),
            active_uri=str(active_target),
            ttl_seconds=ttl_seconds,
            created_at=self._parse_iso_dt(meta.get("created_at"), created_fallback),
            updated_at=self._parse_iso_dt(meta.get("updated_at"), modified_fallback),
            last_accessed_at=self._parse_iso_dt(
                meta.get("last_accessed_at"), modified_fallback
            ),
        )

    async def _hydrate_remote_objects(self, known_shas: set[str]) -> None:
        """Reconcile pre-existing object storage keys when storage_port supports list_objects."""
        if not self._reconcile_remote_objects:
            return
        list_objs_fn = getattr(self._storage_port, "list_objects", None)
        if not callable(list_objs_fn):
            return
        raw_objs = list_objs_fn(prefix="collateral/")
        objs = await raw_objs if inspect.isawaitable(raw_objs) else raw_objs
        now_utc = datetime.now(UTC)
        for obj in objs or []:
            key = str(obj.get("key", "") if isinstance(obj, dict) else obj)
            parts = key.strip("/").split("/")
            if len(parts) != 3 or parts[0] != "collateral":
                continue
            _, sha_part, fname = parts
            clean_sha = sha_part.lower().strip()
            if len(clean_sha) != 64 or clean_sha in known_shas:
                continue
            remote_bundle = self._build_remote_bundle(obj, clean_sha, fname, now_utc)
            if remote_bundle is not None:
                await self._persist_bundle(remote_bundle)
            known_shas.add(clean_sha)

    async def hydrate_from_storage(self) -> int:
        """Hydrate collateral metadata from durable store, on-disk CAS, and object storage.

        Returns:
            Total number of collateral bundles loaded into the registry.
        """
        if self._hydrated:
            return len(self._bundles)
        self._hydrated = True

        # 1. Load durable metadata records from SchedulerStoragePort (ADB / SQLite / memory)
        list_fn = getattr(self._metadata_store, "list_collateral", None)
        if callable(list_fn):
            res = list_fn(limit=2000)
            records = await res if inspect.isawaitable(res) else res
            for item in records or []:
                if item.id not in self._bundles:
                    self._bundles[item.id] = item

        known_shas = {
            b.sha256_checksum.lower()
            for b in self._bundles.values()
            if b.state == CollateralState.APPROVED
        }

        # 2. Reconcile pre-existing on-disk CAS files under active/<sha256>/<filename>
        for bundle in self._scan_active_cas_directory(known_shas):
            if bundle.id not in self._bundles:
                await self._persist_bundle(bundle)

        # 3. Reconcile pre-existing object storage keys
        await self._hydrate_remote_objects(known_shas)

        return len(self._bundles)

    async def register(self, request: IngestionRequest) -> StagedUploadDescriptor:
        """Register a new collateral artifact and prepare its staging descriptor.

        Args:
            request: IngestionRequest specification.

        Returns:
            StagedUploadDescriptor with target upload paths and cache hit indicator.

        Raises:
            HexaqueueError: If path traversal is detected in filename.

        Notes/Architectural Intent:
            Checks for an existing approved bundle matching the SHA-256 digest in CAS.
            If present in active storage, returns an immediate cache hit without re-staging.
        """
        # CAS Cache Deduplication Lookup (approved or in-flight upload/scan)
        existing = await self.find_by_checksum(request.sha256_checksum)
        if existing is not None and existing.state in {
            CollateralState.APPROVED,
            CollateralState.REGISTERED,
            CollateralState.UPLOADED,
            CollateralState.SCANNING,
        }:
            touched = existing.touch()
            await self._persist_bundle(touched)
            uri = touched.active_uri or touched.staging_uri or ""
            return StagedUploadDescriptor(
                bundle=touched,
                upload_url=f"file://{uri}" if uri else "",
                staging_path=str(uri),
                is_cache_hit=True,
            )

        collateral_id = f"col-{uuid4().hex[:10]}"
        safe_filename = Path(request.filename).name
        dest_staging_path = (
            self._staging_dir / collateral_id / safe_filename
        ).resolve()
        if not str(dest_staging_path).startswith(str(self._staging_dir.resolve())):
            msg = f"Path traversal detected in collateral filename: {request.filename}"
            raise HexaqueueError(msg)

        bundle = CollateralBundle(
            id=collateral_id,
            job_id=request.job_id,
            owner=request.owner,
            filename=request.filename,
            size_bytes=request.size_bytes,
            sha256_checksum=request.sha256_checksum,
            kind=request.kind,
            tier=request.tier,
            state=CollateralState.REGISTERED,
            staging_uri=str(dest_staging_path),
            active_uri=None,
            ttl_seconds=request.ttl_seconds,
        )
        await self._persist_bundle(bundle)

        if self._storage_port is not None:
            upload_url = await self._storage_port.generate_presigned_upload_url(
                key=f"collateral/{collateral_id}/{safe_filename}"
            )
        else:
            upload_url = f"file://{dest_staging_path}"

        return StagedUploadDescriptor(
            bundle=bundle,
            upload_url=upload_url,
            staging_path=str(dest_staging_path),
            is_cache_hit=False,
        )

    async def stage_file(
        self,
        collateral_id: str,
        source: bytes | BinaryIO | Path | str,
    ) -> CollateralBundle:
        """Stage file contents directly and verify integrity against registered checksum."""
        bundle = await self.get_bundle(collateral_id)
        if bundle.state == CollateralState.APPROVED:
            return bundle

        if not can_transition_collateral(bundle.state, CollateralState.UPLOADED):
            msg = f"Cannot stage file: illegal state transition from {bundle.state} to UPLOADED"
            raise HexaqueueError(msg)

        dest_path = Path(bundle.staging_uri)
        dest_path.parent.mkdir(exist_ok=True)

        hasher = hashlib.sha256()
        actual_size = 0

        if isinstance(source, bytes):
            hasher.update(source)
            actual_size = len(source)
            dest_path.write_bytes(source)
        elif isinstance(source, (str, Path)) and Path(source).is_file():
            src_path = Path(source)
            with src_path.open("rb") as f_in, dest_path.open("wb") as f_out:
                while chunk := f_in.read(65536):
                    hasher.update(chunk)
                    actual_size += len(chunk)
                    f_out.write(chunk)
        elif hasattr(source, "read"):
            reader = source.read
            with dest_path.open("wb") as f_out:
                while True:
                    raw_chunk = reader(65536)  # ty: ignore
                    if not raw_chunk:
                        break
                    chunk = (
                        raw_chunk.encode("utf-8")
                        if isinstance(raw_chunk, str)
                        else bytes(raw_chunk)
                    )
                    hasher.update(chunk)
                    actual_size += len(chunk)
                    f_out.write(chunk)
        else:
            msg = f"Unsupported source type for collateral staging: {type(source)}"
            raise HexaqueueError(msg)

        actual_sha = hasher.hexdigest()
        if actual_sha.lower() != bundle.sha256_checksum.lower():
            # Checksum mismatch: reject bundle and cleanup staging
            dest_path.unlink()
            rejected_bundle = bundle.model_copy(
                update={
                    "size_bytes": actual_size,
                    "state": CollateralState.REJECTED,
                    "quarantine_reason": (
                        f"SHA-256 checksum mismatch: expected {bundle.sha256_checksum}, "
                        f"got {actual_sha}"
                    ),
                }
            )
            await self._persist_bundle(rejected_bundle)
            msg = f"Checksum mismatch for collateral '{collateral_id}'"
            raise ChecksumMismatchError(msg)

        uploaded_bundle = bundle.model_copy(
            update={
                "size_bytes": actual_size,
                "state": CollateralState.UPLOADED,
            }
        )
        await self._persist_bundle(uploaded_bundle)
        return uploaded_bundle

    async def _upload_promoted_cas_object(
        self, bundle: CollateralBundle, active_path: Path
    ) -> None:
        """Upload a promoted CAS artifact to remote storage with owner metadata when supported."""
        put_fn = getattr(self._storage_port, "put_object", None)
        if not callable(put_fn):
            return
        remote_key = f"collateral/{bundle.sha256_checksum}/{bundle.filename}"
        payload_bytes = active_path.read_bytes()
        put_meta = {
            "id": bundle.id,
            "job_id": bundle.job_id,
            "owner": bundle.owner,
            "kind": str(bundle.kind),
            "tier": str(bundle.tier),
        }
        try:
            sig = inspect.signature(put_fn)
            accepts_meta = "metadata" in sig.parameters
        except (TypeError, ValueError):
            accepts_meta = False
        put_res = (
            put_fn(remote_key, payload_bytes, metadata=put_meta)
            if accepts_meta
            else put_fn(remote_key, payload_bytes)
        )
        if inspect.isawaitable(put_res):
            await put_res

    async def process_quarantine(self, collateral_id: str) -> CollateralBundle:
        """Execute security inspection and promote or isolate collateral."""
        bundle = await self.get_bundle(collateral_id)
        if bundle.state == CollateralState.APPROVED:
            return bundle

        if bundle.state != CollateralState.UPLOADED:
            msg = f"Cannot process quarantine for collateral in state {bundle.state}"
            raise HexaqueueError(msg)

        # Scanning phase
        scanning_bundle = bundle.model_copy(update={"state": CollateralState.SCANNING})
        self._bundles[collateral_id] = scanning_bundle

        if self._security_port:
            next_state, reason = await self._security_port.scan_collateral(
                scanning_bundle
            )
        else:
            next_state, reason = (
                CollateralState.QUARANTINED,
                "No quarantine scanner configured; failing closed.",
            )

        staged_path = Path(bundle.staging_uri)

        if next_state == CollateralState.APPROVED:
            # Promote to CAS active storage: active/<sha256>/<filename>
            active_target_dir = self._active_dir / bundle.sha256_checksum
            active_target_dir.mkdir(exist_ok=True)
            active_path = active_target_dir / bundle.filename
            shutil.copy2(staged_path, active_path)
            if self._storage_port:
                await self._upload_promoted_cas_object(bundle, active_path)

            approved_bundle = bundle.model_copy(
                update={
                    "state": CollateralState.APPROVED,
                    "active_uri": str(active_path),
                }
            )
            await self._persist_bundle(approved_bundle)
            return approved_bundle

        if next_state == CollateralState.QUARANTINED:
            quarantine_target_dir = self._quarantine_dir / bundle.id
            quarantine_target_dir.mkdir(exist_ok=True)
            quarantine_path = quarantine_target_dir / bundle.filename
            shutil.move(staged_path, quarantine_path)

            quarantined_bundle = bundle.model_copy(
                update={
                    "state": CollateralState.QUARANTINED,
                    "staging_uri": str(quarantine_path),
                    "quarantine_reason": reason
                    or "Threat detected during security scan",
                }
            )
            await self._persist_bundle(quarantined_bundle)
            return quarantined_bundle

        # Rejected
        rejected_bundle = bundle.model_copy(
            update={
                "state": CollateralState.REJECTED,
                "quarantine_reason": reason or "Security scan rejected artifact",
            }
        )
        await self._persist_bundle(rejected_bundle)
        return rejected_bundle

    async def get_bundle(self, collateral_id: str) -> CollateralBundle:
        """Retrieve current metadata and status of a collateral bundle."""
        await self.hydrate_from_storage()
        if collateral_id not in self._bundles:
            get_fn = getattr(self._metadata_store, "get_collateral", None)
            if callable(get_fn):
                res = get_fn(collateral_id)
                persisted = await res if inspect.isawaitable(res) else res
                if persisted is not None:
                    self._bundles[collateral_id] = persisted
                    return persisted
            msg = f"Collateral with id '{collateral_id}' not found"
            raise HexaqueueError(msg)
        return self._bundles[collateral_id]

    async def find_by_checksum(self, sha256_checksum: str) -> CollateralBundle | None:
        """Search Content-Addressable Storage for an approved or in-flight bundle by digest."""
        await self.hydrate_from_storage()
        clean_sha = sha256_checksum.lower().strip()
        in_flight: CollateralBundle | None = None
        in_flight_states = {
            CollateralState.REGISTERED,
            CollateralState.UPLOADED,
            CollateralState.SCANNING,
        }
        for bundle in self._bundles.values():
            if bundle.sha256_checksum.lower() != clean_sha:
                continue
            if (
                bundle.state == CollateralState.APPROVED
                and bundle.active_uri is not None
                and Path(bundle.active_uri).exists()
            ):
                return bundle
            if in_flight is None and bundle.state in in_flight_states:
                in_flight = bundle

        # Disk discovery in active CAS directory
        target_dir = self._active_dir / clean_sha
        if target_dir.is_dir():
            files = [
                f
                for f in target_dir.iterdir()
                if f.is_file() and not f.name.endswith(".meta.json")
            ]
            if files:
                active_file = files[0]
                discovered = self._build_bundle_from_disk(active_file, clean_sha)
                await self._persist_bundle(discovered)
                return discovered
        return in_flight

    async def get_download_url(self, collateral_id: str) -> str:
        """Vend a download URL or verified file URI for an approved collateral bundle.

        Args:
            collateral_id: Collateral bundle identifier.

        Returns:
            Direct presigned download URL or verified local file URI.

        Raises:
            HexaqueueError: If collateral is not found or not in APPROVED state.
        """
        bundle = await self.get_bundle(collateral_id)
        if bundle.state != CollateralState.APPROVED or not bundle.active_uri:
            msg = (
                f"Cannot vend download URL: collateral '{collateral_id}' "
                f"is in state '{bundle.state}', not APPROVED"
            )
            raise HexaqueueError(msg)

        if self._storage_port is not None:
            safe_filename = Path(bundle.filename).name
            return await self._storage_port.generate_presigned_download_url(
                key=f"collateral/{bundle.sha256_checksum}/{safe_filename}"
            )

        return f"file://{bundle.active_uri}"

    async def pin_bundle(self, collateral_id: str) -> CollateralBundle:
        """Pin a collateral bundle to declare active usage by a running job."""
        bundle = await self.get_bundle(collateral_id)
        pinned = bundle.pin()
        await self._persist_bundle(pinned)
        return pinned

    async def unpin_bundle(self, collateral_id: str) -> CollateralBundle:
        """Unpin a collateral bundle upon job termination, release, or cancellation."""
        bundle = await self.get_bundle(collateral_id)
        try:
            unpinned = bundle.unpin()
        except ValueError as exc:
            raise HexaqueueError(str(exc)) from exc
        await self._persist_bundle(unpinned)
        return unpinned

    async def evict_expired(
        self,
        max_age_seconds: int | None = None,
        high_watermark_bytes: int | None = None,
    ) -> list[str]:
        """Evict eligible unpinned temporary collateral bundles based on TTL and LRU thresholds."""
        await self.hydrate_from_storage()
        now = datetime.now(UTC)
        evicted_ids: list[str] = []

        # Find eligible candidates: TEMPORARY tier and active_pin_count == 0
        eligible = [
            b
            for b in self._bundles.values()
            if b.tier == CollateralTier.TEMPORARY
            and b.active_pin_count == 0
            and b.state == CollateralState.APPROVED
        ]

        # 1. TTL-based eviction (checks custom bundle ttl_seconds or default max_age_seconds)
        for b in list(eligible):
            bundle_ttl = b.ttl_seconds if b.ttl_seconds is not None else max_age_seconds
            if bundle_ttl is not None:
                cutoff = now - timedelta(seconds=bundle_ttl)
                if b.last_accessed_at < cutoff:
                    self._purge_bundle(b)
                    await self._delete_remote_object(b)
                    await self._delete_persisted_bundle(b.id)
                    evicted_ids.append(b.id)
                    eligible.remove(b)

        # 2. High-watermark LRU eviction
        if high_watermark_bytes is not None:
            # Calculate current total storage of active temporary bundles
            total_bytes = sum(
                b.size_bytes
                for b in self._bundles.values()
                if b.tier == CollateralTier.TEMPORARY
            )
            if total_bytes > high_watermark_bytes:
                # Sort eligible candidates by last_accessed_at ascending (oldest first)
                eligible.sort(key=lambda b: b.last_accessed_at)
                for b in eligible:
                    if total_bytes <= high_watermark_bytes:
                        break
                    self._purge_bundle(b)
                    await self._delete_remote_object(b)
                    await self._delete_persisted_bundle(b.id)
                    evicted_ids.append(b.id)
                    total_bytes -= b.size_bytes

        return evicted_ids

    async def list_bundles(self) -> list[CollateralBundle]:
        """List all registered collateral bundles ordered newest-first."""
        await self.hydrate_from_storage()
        return sorted(
            self._bundles.values(),
            key=lambda b: b.created_at,
            reverse=True,
        )

    async def promote_bundle(self, collateral_id: str) -> CollateralBundle:
        """Promote a TEMPORARY collateral bundle to PERMANENT retention tier."""
        bundle = await self.get_bundle(collateral_id)
        if bundle.tier == CollateralTier.PERMANENT:
            return bundle
        promoted = bundle.model_copy(
            update={
                "tier": CollateralTier.PERMANENT,
                "updated_at": datetime.now(UTC),
            }
        )
        await self._persist_bundle(promoted)
        return promoted

    async def delete_bundle(self, collateral_id: str) -> str:
        """Delete an unpinned collateral bundle from storage and memory registry."""
        bundle = await self.get_bundle(collateral_id)
        if bundle.active_pin_count > 0:
            msg = f"Cannot delete collateral {collateral_id}: active_pin_count={bundle.active_pin_count}"
            raise HexaqueueError(msg)
        self._purge_bundle(bundle)
        await self._delete_remote_object(bundle)
        await self._delete_persisted_bundle(collateral_id)
        return collateral_id

    def _purge_bundle(self, bundle: CollateralBundle) -> None:
        """Purge bundle files and sidecar metadata from disk and memory registry."""
        if bundle.active_uri:
            active_path = Path(bundle.active_uri)
            sidecar = self._sidecar_path(active_path)
            if sidecar.exists():
                sidecar.unlink()
            if active_path.exists():
                active_path.unlink()
            # Remove parent hash directory if empty
            parent_dir = active_path.parent
            if parent_dir.is_dir() and not any(parent_dir.iterdir()):
                parent_dir.rmdir()
        if bundle.id in self._bundles:
            del self._bundles[bundle.id]


__all__ = [
    "LocalCollateralServiceAdapter",
]
