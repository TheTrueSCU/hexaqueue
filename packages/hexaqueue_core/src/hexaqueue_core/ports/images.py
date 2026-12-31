"""Abstract port for querying and labeling cloud-native worker golden images.

Notes/Architectural Intent:
    Keeps CLI commands and dashboard views decoupled from provider CLIs/SDKs so
    GCP (Slice 2b), OCI (Slice 3), and future AWS/Azure adapters share one
    uniform contract over ``WorkerImageRecord`` and ``ImageLifecycleState``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from hexaqueue_core.domain.images import ImageLifecycleState, WorkerImageRecord


class ImageRegistryPort(ABC):
    """Port for listing and updating lifecycle labels on golden images."""

    @abstractmethod
    def list_images(self, *, role: str = "worker") -> list[WorkerImageRecord]:
        """List built golden images matching ``role`` from the native store.

        Args:
            role: Image role filter (defaults to ``"worker"``).

        Returns:
            List of ``WorkerImageRecord`` entries ordered newest first.

        Raises:
            RuntimeError: If the underlying cloud registry query fails.
        """

    @abstractmethod
    def set_image_state(
        self,
        image_id: str,
        state: ImageLifecycleState,
    ) -> None:
        """Update the cloud-level ``hq-state`` tag/label for ``image_id``.

        Args:
            image_id: Native image name or ID.
            state: New lifecycle state to persist on the cloud resource.

        Raises:
            RuntimeError: If updating the cloud label/tag fails.
        """


__all__ = [
    "ImageRegistryPort",
]
