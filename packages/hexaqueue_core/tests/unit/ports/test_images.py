"""Unit tests for ImageRegistryPort abstract interface."""

from __future__ import annotations

from abc import ABC

from hexaqueue_core.ports.images import ImageRegistryPort


def test_image_registry_port_is_abstract() -> None:
    """ImageRegistryPort defines the required abstract methods."""
    assert issubclass(ImageRegistryPort, ABC)
    assert ImageRegistryPort.__abstractmethods__ == frozenset(
        {"list_images", "set_image_state"}
    )
