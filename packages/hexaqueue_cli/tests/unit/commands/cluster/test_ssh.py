"""Unit tests for cluster SSH helpers."""

from hexaqueue_cli.commands.cluster.ssh import _apply_ssh_directive


def test_apply_ssh_directive_smoke() -> None:
    """Verify _apply_ssh_directive populates host."""
    entry: dict[str, object] = {}
    _apply_ssh_directive("hostname", "10.0.0.1", entry)
    assert entry["host"] == "10.0.0.1"
