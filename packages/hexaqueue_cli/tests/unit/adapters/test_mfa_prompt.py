"""Unit tests for hexaqueue_cli.adapters.mfa_prompt (#353)."""

from __future__ import annotations

import pytest

from hexaqueue_cli.adapters.mfa_prompt import (
    is_step_up_required_error,
    prompt_mfa_code,
)


def test_is_step_up_required_error() -> None:
    assert is_step_up_required_error(403, {"detail": {"code": "mfa_step_up_required"}})
    assert not is_step_up_required_error(403, {"detail": {"code": "other"}})
    assert not is_step_up_required_error(
        401, {"detail": {"code": "mfa_step_up_required"}}
    )
    assert not is_step_up_required_error(403, "not-a-dict")


def test_prompt_mfa_code_interactive_and_non_tty() -> None:
    code = prompt_mfa_code(
        is_tty_fn=lambda: True,
        prompt_fn=lambda _msg: " 123456 ",
    )
    assert code == "123456"

    with pytest.raises(ValueError, match="empty"):
        prompt_mfa_code(is_tty_fn=lambda: True, prompt_fn=lambda _msg: "   ")

    with pytest.raises(RuntimeError, match="not an interactive terminal"):
        prompt_mfa_code(is_tty_fn=lambda: False)
