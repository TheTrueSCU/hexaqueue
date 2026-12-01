"""CLI option factories and formatting resolvers for Hexaqueue CLI applications.

Notes/Architectural Intent:
    Provides standardized Typer option factories and stdout pipe-detection routines.
    When format is 'auto', automatically routes to structured JSON when piped into
    downstream Unix utilities (jq, grep) or styled Rich/table output when attached to an
    interactive TTY. Aligns with the Hexa ecosystem CLI standards.
"""

from __future__ import annotations

import sys
from enum import Enum
from typing import Any

import typer

from hexaqueue_cli.domain.options import OutputFormat

__all__ = [
    "format_option",
    "parse_group_path",
    "resolve_format",
    "url_option",
]


def parse_group_path(raw_group: str) -> tuple[str, ...]:
    """Parse and validate a slash-separated hierarchical group path string.

    Args:
        raw_group: CLI group path string (e.g. ``"suite-a/unit"``).

    Returns:
        Validated tuple of non-empty group path segments.

    Raises:
        ValueError: If the string is empty or contains blank, ``.``, ``..``, or
            backslash segments.

    Notes/Architectural Intent:
        Matches the exact segment validation rules enforced by ``JobSpec`` and
        ``CancelGroupCommand`` so CLI option parsing rejects malformed paths early.
    """
    if not raw_group:
        msg = "Group path must not be empty."
        raise ValueError(msg)
    segments = tuple(raw_group.split("/"))
    for segment in segments:
        if not segment.strip() or segment in {".", ".."} or "\\" in segment:
            msg = f"Invalid group_path segment: '{segment}'."
            raise ValueError(msg)
    return segments


def resolve_format(
    format_type: str | OutputFormat,
    default_tty: str = "table",
    default_pipe: str = "json",
) -> str:
    """Resolve an output format string, handling auto-detection for pipes.

    Args:
        format_type: The format chosen by user or default ('auto', 'table', 'json', etc.).
        default_tty: Default format when connected to an interactive terminal.
        default_pipe: Default format when stdout is piped or redirected.

    Returns:
        Normalized lowercase format string (e.g. 'table', 'json', 'rich').

    Notes/Architectural Intent:
        When format_type is 'auto', inspects sys.stdout.isatty() to choose between
        structured machine-readable format for pipelines or visual format for humans.
    """
    raw = (
        format_type.value
        if isinstance(format_type, Enum)
        else str(format_type).lower().strip()
    )
    if raw == OutputFormat.AUTO.value:
        if not sys.stdout.isatty():
            return default_pipe
        return default_tty
    return raw


def format_option(
    default: str = "table",
    help_text: str = "Output presentation format (table, json, markdown, rich, plain, auto).",
) -> Any:
    """Construct a standardized Typer option for format selection.

    Args:
        default: Default format option value.
        help_text: Help string to render in CLI usage catalogs.

    Returns:
        Configured Typer Option specification.

    Notes/Architectural Intent:
        Standardizes '-f' / '--format' flag across all Hexaqueue CLI commands.
    """
    return typer.Option(default, "-f", "--format", help=help_text)


def url_option(
    help_text: str = (
        "Remote Hexaqueue controller URL "
        "(or set HEXAQUEUE_CONTROLLER_URL / HEXAQUEUE_URL)."
    ),
) -> Any:
    """Construct a standardized Typer option for remote controller URL selection.

    Args:
        help_text: Help string to render in CLI usage catalogs.

    Returns:
        Configured Typer Option specification.

    Notes/Architectural Intent:
        Standardizes '--url' / '--controller-url' flag across CLI subcommands while
        allowing ``resolve_controller_url`` to enforce explicit > callback > env precedence.
    """
    return typer.Option(None, "--url", "--controller-url", help=help_text)
