"""Unit tests for hexaqueue_worker.adapters.agent.__main__ entrypoint."""

from __future__ import annotations

import runpy
from unittest.mock import patch


def test_agent_module_entrypoint_calls_main() -> None:
    """Verify ``python -m hexaqueue_worker.adapters.agent`` invokes ``worker.main``."""
    with patch("hexaqueue_worker.adapters.agent.worker.main") as mock_main:
        runpy.run_module("hexaqueue_worker.adapters.agent", run_name="__main__")
        mock_main.assert_called_once_with()
