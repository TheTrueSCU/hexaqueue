"""Unit tests for cluster ops subcommands."""

from hexaqueue_cli.commands.cluster.ops import _parse_since_option


def test_parse_since_option_smoke() -> None:
    """Verify _parse_since_option handles None."""
    assert _parse_since_option(None) is None
