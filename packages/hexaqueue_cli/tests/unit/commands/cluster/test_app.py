"""Unit tests for cluster Typer app."""

from hexaqueue_cli.commands.cluster.app import app


def test_cluster_app_name() -> None:
    """Verify cluster Typer app is named cluster."""
    assert app.info.name == "cluster"
