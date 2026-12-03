"""Local 0600 JSON file adapter for durable standalone cluster settings.

Notes/Architectural Intent:
    Provides durable local persistence (defaulting to
    ``~/.config/hexaqueue/settings.json``) with strict ``0600`` file
    permissions and atomic write-and-replace semantics for standalone or
    single-node deployments without an external database.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.settings import ClusterSettingRecord
from hexaqueue_core.ports.settings import ClusterSettingsPort

__all__ = [
    "default_settings_file_path",
    "JsonFileClusterSettingsAdapter",
]


def default_settings_file_path() -> Path:
    """Return default ``~/.config/hexaqueue/settings.json`` path."""
    return Path.home() / ".config" / "hexaqueue" / "settings.json"


class JsonFileClusterSettingsAdapter(ClusterSettingsPort):
    """Durable ``0600`` JSON file implementation of ``ClusterSettingsPort``.

    Args:
        file_path: Target JSON file path; defaults to
            ``HEXAQUEUE_SETTINGS_FILE`` or ``~/.config/hexaqueue/settings.json``.
    """

    def __init__(self, file_path: Path | str | None = None) -> None:
        """Initialize the JSON file settings adapter."""
        env_path = os.environ.get("HEXAQUEUE_SETTINGS_FILE")
        resolved = file_path or env_path or default_settings_file_path()
        self._path = Path(resolved).expanduser()
        self._lock = asyncio.Lock()

    @property
    def file_path(self) -> Path:
        """Return the configured settings JSON file path."""
        return self._path

    def _read_all_sync(self) -> dict[str, ClusterSettingRecord]:
        """Read and validate all persisted records from disk."""
        if not self._path.exists():
            return {}
        try:
            raw_text = self._path.read_text(encoding="utf-8")
            if not raw_text.strip():
                return {}
            payload: dict[str, Any] = json.loads(raw_text)
        except (OSError, json.JSONDecodeError) as exc:
            msg = f"Failed to read cluster settings file {self._path}: {exc}"
            raise HexaqueueError(msg) from exc

        records: dict[str, ClusterSettingRecord] = {}
        for ns, item in payload.items():
            records[ns] = ClusterSettingRecord.model_validate(item)
        return records

    def _write_all_sync(self, records: dict[str, ClusterSettingRecord]) -> None:
        """Atomically write all records to disk with ``0600`` permissions."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            self._path.parent.chmod(0o700)
        serialized = {
            ns: rec.model_dump(mode="json") for ns, rec in sorted(records.items())
        }
        data = json.dumps(serialized, indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self._path.parent),
            prefix=".settings-",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(data)
            tmp_path.replace(self._path)
            self._path.chmod(0o600)
        except OSError as exc:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            msg = f"Failed to write cluster settings file {self._path}: {exc}"
            raise HexaqueueError(msg) from exc

    async def get_record(self, namespace: str) -> ClusterSettingRecord | None:
        """Fetch persisted record for ``namespace`` from disk."""
        async with self._lock:
            records = await asyncio.to_thread(self._read_all_sync)
            return records.get(namespace)

    async def put_record(self, record: ClusterSettingRecord) -> ClusterSettingRecord:
        """Persist ``record`` to disk with ``0600`` permissions."""
        async with self._lock:
            records = await asyncio.to_thread(self._read_all_sync)
            records[record.namespace] = record
            await asyncio.to_thread(self._write_all_sync, records)
            return record

    async def delete_record(self, namespace: str) -> bool:
        """Remove persisted override for ``namespace`` from disk."""
        async with self._lock:
            records = await asyncio.to_thread(self._read_all_sync)
            if namespace not in records:
                return False
            del records[namespace]
            await asyncio.to_thread(self._write_all_sync, records)
            return True

    async def list_records(self) -> list[ClusterSettingRecord]:
        """List all persisted records from disk sorted by namespace."""
        async with self._lock:
            records = await asyncio.to_thread(self._read_all_sync)
            return [records[k] for k in sorted(records)]
