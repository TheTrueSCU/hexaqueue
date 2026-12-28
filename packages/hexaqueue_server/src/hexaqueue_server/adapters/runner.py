"""Server process runner and engine execution adapter.

Notes/Architectural Intent:
    Wraps hexastack-fastapi's run_server engine dispatcher (supporting 'uvicorn'
    and high-performance Rust 'granian' ASGI servers). When a separate internal
    ``worker_port`` is configured, binds both sockets and serves them on a single
    Uvicorn asyncio event loop to eliminate dual-uvicorn GIL contention and
    cross-loop lifespan shutdown errors.
"""

import asyncio
import socket
from collections.abc import Sequence
from typing import Any

from hexastack_core.domain.exceptions import MissingDependencyError
from hexastack_core.ports.container import ContainerPort
from hexastack_core.utils.imports import require_dependency
from hexastack_fastapi.adapters.server import run_server

from hexaqueue_server.adapters.api.app import create_server_app
from hexaqueue_server.domain.config import ServerConfig
from hexaqueue_server.infra.bootstrap import bootstrap_server_container


def _bind_tcp_socket(host: str, port: int, backlog: int = 2048) -> socket.socket:
    """Bind and listen on a reusable TCP socket for ``(host, port)``."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family=family, type=socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(backlog)
        sock.set_inheritable(True)
    except Exception:
        sock.close()
        raise
    return sock


def _run_dual_socket_uvicorn(
    app: Any,
    *,
    host: str,
    ports: Sequence[int],
    **extra_kwargs: Any,
) -> None:
    """Serve ``app`` across multiple TCP ports on a single Uvicorn asyncio loop.

    Args:
        app: ASGI application instance.
        host: Bind host address shared across all sockets.
        ports: Sequence of TCP ports to bind and serve concurrently.
        **extra_kwargs: Additional keyword arguments passed to ``uvicorn.Config``.

    Notes/Architectural Intent:
        Replaces the legacy daemon ``hexaqueue-worker-listener`` thread so that
        control-plane (``:8000``) and worker (``:8001``) traffic share a single
        event loop and lifespan without GIL contention or cross-loop teardown errors.
    """
    uvicorn = require_dependency(
        "uvicorn",
        extra="fastapi",
        package="hexastack-fastapi",
        feature_name="run_hexaqueue_server",
    )
    sockets: list[socket.socket] = []
    try:
        for port in ports:
            sockets.append(_bind_tcp_socket(host, port))
        primary_port = ports[0]
        config = uvicorn.Config(
            app=app,
            host=host,
            port=primary_port,
            **extra_kwargs,
        )
        server = uvicorn.Server(config=config)
        asyncio.run(server.serve(sockets=sockets))
    finally:
        for sock in sockets:
            sock.close()


def run_hexaqueue_server(
    config: ServerConfig | None = None,
    *,
    fallback_to_uvicorn: bool = True,
    container: ContainerPort | None = None,
    **extra_kwargs: Any,
) -> None:
    """Execute Hexaqueue Server using the configured ASGI engine.

    Args:
        config: Optional ServerConfig with host, port, engine, and role settings.
        fallback_to_uvicorn: If True, falls back to Uvicorn if Granian is requested
            but not installed.
        container: Optional ContainerPort dependency injection container.
        **extra_kwargs: Extra keyword arguments forwarded to run_server.

    Raises:
        MissingDependencyError: If the chosen engine is missing and fallback is False.
    """
    cfg = config or ServerConfig()
    di = container or bootstrap_server_container(config=cfg)
    app = create_server_app(config=cfg, container=di)

    worker_port = cfg.worker_port
    if worker_port is not None and worker_port != cfg.port:
        _run_dual_socket_uvicorn(
            app=app,
            host=cfg.host,
            ports=(cfg.port, worker_port),
            **extra_kwargs,
        )
        return

    engine_to_use = cfg.engine.lower().strip()
    try:
        run_server(
            app=app,
            engine=engine_to_use,
            host=cfg.host,
            port=cfg.port,
            reload=cfg.reload,
            workers=cfg.workers,
            **extra_kwargs,
        )
    except MissingDependencyError:
        if fallback_to_uvicorn and engine_to_use != "uvicorn":
            run_server(
                app=app,
                engine="uvicorn",
                host=cfg.host,
                port=cfg.port,
                reload=cfg.reload,
                workers=cfg.workers,
                **extra_kwargs,
            )
        else:
            raise


__all__ = [
    "run_hexaqueue_server",
]
