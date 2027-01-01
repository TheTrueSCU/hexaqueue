"""Mesh authentication key adapters for hexaqueue-server."""

from hexaqueue_server.adapters.mesh.tailscale import TailscaleOAuthKeyAdapter

__all__ = [
    "TailscaleOAuthKeyAdapter",
]
