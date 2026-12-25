"""Unit tests for callback port contracts."""

from __future__ import annotations

import inspect

from hexastack_core.ports.composite import is_single_adapter_only

from hexaqueue_server.ports.callbacks import CallbackOutboxPort, GitHubCallbackPort


def test_callback_ports_are_abstract() -> None:
    """Verify CallbackOutboxPort and GitHubCallbackPort enforce ABC contracts."""
    assert inspect.isabstract(CallbackOutboxPort)
    assert inspect.isabstract(GitHubCallbackPort)
    assert "enqueue_callback" in CallbackOutboxPort.__abstractmethods__
    assert "complete_check_run" in GitHubCallbackPort.__abstractmethods__


def test_callback_outbox_port_is_single_adapter_only() -> None:
    """Verify CallbackOutboxPort forbids compositing."""
    assert is_single_adapter_only(CallbackOutboxPort) is True
