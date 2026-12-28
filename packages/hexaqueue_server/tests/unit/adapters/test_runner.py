"""Unit tests for run_hexaqueue_server runner adapter."""

from unittest.mock import patch

import pytest
from hexastack_core.domain.exceptions import MissingDependencyError

from hexaqueue_server.adapters.runner import run_hexaqueue_server
from hexaqueue_server.domain.config import ServerConfig


def test_run_hexaqueue_server_default_uvicorn() -> None:
    """Verify run_hexaqueue_server executes uvicorn by default."""
    with patch("hexaqueue_server.adapters.runner.run_server") as mock_run:
        run_hexaqueue_server()
        assert mock_run.called
        kwargs = mock_run.call_args.kwargs
        assert kwargs["engine"] == "uvicorn"
        assert kwargs["host"] == "0.0.0.0"
        assert kwargs["port"] == 8000


def test_run_hexaqueue_server_granian_engine() -> None:
    """Verify run_hexaqueue_server passes granian engine when requested."""
    cfg = ServerConfig(engine="granian", port=9000)
    with patch("hexaqueue_server.adapters.runner.run_server") as mock_run:
        run_hexaqueue_server(config=cfg)
        assert mock_run.called
        kwargs = mock_run.call_args.kwargs
        assert kwargs["engine"] == "granian"
        assert kwargs["port"] == 9000


def test_run_hexaqueue_server_fallback_to_uvicorn() -> None:
    """Verify run_hexaqueue_server gracefully falls back to uvicorn if granian is missing."""
    cfg = ServerConfig(engine="granian")
    calls: list[str] = []

    def fake_run_server(*args: object, **kwargs: object) -> None:
        eng = kwargs.get("engine")
        calls.append(str(eng))
        if eng == "granian":
            raise MissingDependencyError("granian not installed")

    with patch(
        "hexaqueue_server.adapters.runner.run_server", side_effect=fake_run_server
    ):
        run_hexaqueue_server(config=cfg, fallback_to_uvicorn=True)
        assert calls == ["granian", "uvicorn"]


def test_run_hexaqueue_server_no_fallback_raises() -> None:
    """Verify run_hexaqueue_server raises MissingDependencyError if fallback is disabled."""
    cfg = ServerConfig(engine="granian")

    with (
        patch(
            "hexaqueue_server.adapters.runner.run_server",
            side_effect=MissingDependencyError("granian missing"),
        ),
        pytest.raises(MissingDependencyError, match="granian missing"),
    ):
        run_hexaqueue_server(config=cfg, fallback_to_uvicorn=False)


def test_run_hexaqueue_server_dual_socket_single_loop() -> None:
    """Verify run_hexaqueue_server binds both ports on a single uvicorn loop when worker_port is set."""
    cfg = ServerConfig(port=8000, worker_port=8001)

    with (
        patch("hexaqueue_server.adapters.runner._run_dual_socket_uvicorn") as mock_dual,
        patch("hexaqueue_server.adapters.runner.run_server") as mock_run,
    ):
        run_hexaqueue_server(config=cfg)
        assert mock_dual.called
        assert not mock_run.called
        kwargs = mock_dual.call_args.kwargs
        assert kwargs["host"] == "0.0.0.0"
        assert kwargs["ports"] == (8000, 8001)


def test_bind_tcp_socket_binds_ephemeral_port() -> None:
    """Verify _bind_tcp_socket binds, listens, and closes cleanly on loopback."""
    from hexaqueue_server.adapters.runner import _bind_tcp_socket

    sock = _bind_tcp_socket("127.0.0.1", 0)
    try:
        bound_host, bound_port = sock.getsockname()
        assert bound_host == "127.0.0.1"
        assert bound_port > 0
    finally:
        sock.close()


def test_run_dual_socket_uvicorn_serves_both_sockets() -> None:
    """Verify _run_dual_socket_uvicorn passes both bound sockets to uvicorn.Server.serve."""
    from unittest.mock import AsyncMock, MagicMock

    from hexaqueue_server.adapters.runner import _run_dual_socket_uvicorn

    fake_uvicorn = MagicMock()
    fake_server = MagicMock()
    fake_server.serve = AsyncMock(return_value=None)
    fake_uvicorn.Server.return_value = fake_server

    with patch(
        "hexaqueue_server.adapters.runner.require_dependency",
        return_value=fake_uvicorn,
    ):
        _run_dual_socket_uvicorn(object(), host="127.0.0.1", ports=(0, 0))

    assert fake_uvicorn.Config.called
    assert fake_server.serve.await_count == 1
    serve_sockets = fake_server.serve.call_args.kwargs["sockets"]
    assert len(serve_sockets) == 2
    assert all(sock.fileno() == -1 for sock in serve_sockets)
