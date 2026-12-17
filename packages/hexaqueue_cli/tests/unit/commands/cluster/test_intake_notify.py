"""Unit tests for cluster intake and notify subcommands."""

from hexaqueue_cli.commands.cluster.intake_notify import intake_app, notify_app


def test_intake_notify_apps_exist() -> None:
    """Verify intake_app and notify_app are registered."""
    assert intake_app is not None
    assert notify_app is not None
