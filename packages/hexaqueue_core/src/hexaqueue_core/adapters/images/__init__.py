"""Cloud-native golden image registry adapters (#504)."""

from hexaqueue_core.adapters.images.gcp import (
    GcpImageRegistryAdapter,
    parse_gcp_image_record,
)
from hexaqueue_core.adapters.images.oci import (
    OciImageRegistryAdapter,
    parse_oci_image_record,
)

__all__ = [
    "GcpImageRegistryAdapter",
    "OciImageRegistryAdapter",
    "parse_gcp_image_record",
    "parse_oci_image_record",
]
