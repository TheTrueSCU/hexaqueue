"""Tests for StorageVolumePort and VolumeAllocation."""

import inspect

import pytest

from hexaqueue_core.ports.storage import (
    PresignedStoragePort,
    StorageVolumePort,
    VolumeAllocation,
)


def test_storage_volume_port_is_abstract() -> None:
    """Verify StorageVolumePort is an abstract interface."""
    assert inspect.isabstract(StorageVolumePort)
    assert "allocate_scratch" in StorageVolumePort.__abstractmethods__


def test_presigned_storage_port_is_abstract() -> None:
    """Verify PresignedStoragePort is an abstract interface."""
    assert inspect.isabstract(PresignedStoragePort)
    assert "storage_provider" in PresignedStoragePort.__abstractmethods__
    assert "storage_region" in PresignedStoragePort.__abstractmethods__
    assert "generate_presigned_upload_url" in PresignedStoragePort.__abstractmethods__
    assert "put_object_bytes" in PresignedStoragePort.__abstractmethods__
    assert "get_object_bytes" in PresignedStoragePort.__abstractmethods__
    assert "list_objects" in PresignedStoragePort.__abstractmethods__


def test_presigned_storage_port_requires_cas_methods() -> None:
    """Verify concrete subclasses must implement all abstract CAS methods."""

    class _IncompleteAdapter(PresignedStoragePort):
        async def generate_presigned_upload_url(
            self,
            key: str,
            content_type: str | None = None,
            expires_in_seconds: int = 3600,
        ) -> str:
            return f"https://example/{key}"

        async def generate_presigned_download_url(
            self,
            key: str,
            expires_in_seconds: int = 3600,
        ) -> str:
            return f"https://example/{key}"

        async def object_exists(self, key: str) -> bool:
            return False

        async def get_object_metadata(self, key: str) -> dict[str, str]:
            return {}

        async def delete_object(self, key: str) -> None:
            return None

    with pytest.raises(TypeError, match="abstract"):
        _IncompleteAdapter()  # type: ignore[abstract]  # ty: ignore[abstract-class-instantiation]


def test_volume_allocation_model() -> None:
    """Verify VolumeAllocation model and validation."""
    vol = VolumeAllocation(volume_id="vol-1", mount_path="/mnt/scratch", size_mb=1024)
    assert vol.volume_id == "vol-1"
    assert vol.mount_path == "/mnt/scratch"
    assert vol.size_mb == 1024
    assert vol.is_ephemeral is True

    with pytest.raises(ValueError, match="volume_id cannot be empty"):
        VolumeAllocation(volume_id="  ", mount_path="/mnt/scratch", size_mb=1024)

    with pytest.raises(ValueError, match="mount_path cannot be empty"):
        VolumeAllocation(volume_id="vol-1", mount_path="  ", size_mb=1024)
