"""Shared Typer app and Rich console for hq cluster subcommands."""

import typer
from rich.console import Console

app = typer.Typer(
    name="cluster",
    help="Manage and monitor remote cluster nodes, SSH tunnels, and CSP controllers",
    no_args_is_help=True,
)
console = Console()
