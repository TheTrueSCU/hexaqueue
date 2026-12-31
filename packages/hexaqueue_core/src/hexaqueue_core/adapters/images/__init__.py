"""Cloud-native golden image registry adapters (#504)."""

from hexaqueue_core.adapters.images.gcp import (
    GcpImageRegistryAdapter,
    parse_gcp_image_record,
)

__all__ = [
    "GcpImageRegistryAdapter",
    "parse_gcp_image_record",
]
