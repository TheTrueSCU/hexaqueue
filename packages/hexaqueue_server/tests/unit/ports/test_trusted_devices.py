"""Unit tests verifying TrustedDeviceStorePort is abstract."""

from __future__ import annotations

import pytest

from hexaqueue_server.ports.trusted_devices import TrustedDeviceStorePort


@pytest.mark.parametrize("port_cls", [TrustedDeviceStorePort])
def test_trusted_device_store_port_is_abstract(port_cls: type[object]) -> None:
    with pytest.raises(TypeError):
        port_cls()
