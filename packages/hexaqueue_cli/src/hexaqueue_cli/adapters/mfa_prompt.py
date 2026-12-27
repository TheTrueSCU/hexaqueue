"""Interactive CLI MFA / step-up prompting helpers for ``hq`` (#353).

Notes/Architectural Intent:
    Prompts for TOTP or single-use recovery codes only on interactive TTY
    sessions. Headless CI pipelines, pipes, and automation scripts fail fast
    with actionable guidance pointing to scoped API tokens or GitHub OIDC.
"""

from __future__ import annotations

import getpass
import sys
from collections.abc import Callable


def is_interactive_tty() -> bool:
    """Return True when stdin is attached to an interactive terminal."""
    return bool(sys.stdin is not None and sys.stdin.isatty())


def is_step_up_required_error(status_code: int, payload: object) -> bool:
    """Return True when an HTTP response indicates ``mfa_step_up_required``.

    Args:
        status_code: HTTP response status code.
        payload: Parsed JSON response body (or arbitrary object).

    Returns:
        True when ``status_code == 403`` and ``detail.code == "mfa_step_up_required"``.
    """
    if status_code != 403 or not isinstance(payload, dict):
        return False
    detail = payload.get("detail")
    return isinstance(detail, dict) and detail.get("code") == "mfa_step_up_required"


def prompt_mfa_code(
    *,
    reason: str = "MFA verification required",
    prompt_fn: Callable[[str], str] | None = None,
    is_tty_fn: Callable[[], bool] | None = None,
) -> str:
    """Prompt interactively for a TOTP or recovery code, failing fast on non-TTY.

    Args:
        reason: Context label displayed before the prompt.
        prompt_fn: Optional input callable (defaults to ``getpass.getpass``).
        is_tty_fn: Optional TTY detector (defaults to ``is_interactive_tty``).

    Returns:
        Stripped MFA code string supplied by the user.

    Raises:
        RuntimeError: If invoked in a non-interactive environment (CI/pipe).
        ValueError: If the user submits an empty code.
    """
    tty_check = is_tty_fn or is_interactive_tty
    if not tty_check():
        msg = (
            f"{reason}, but stdin is not an interactive terminal. "
            "Use a scoped API token, GitHub OIDC, or run interactively in a TTY."
        )
        raise RuntimeError(msg)

    reader = prompt_fn or getpass.getpass
    code = reader(f"{reason} — enter 6-digit TOTP or recovery code: ").strip()
    if not code:
        raise ValueError("MFA verification code cannot be empty.")
    return code


__all__ = [
    "is_interactive_tty",
    "is_step_up_required_error",
    "prompt_mfa_code",
]
