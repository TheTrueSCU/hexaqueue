"""Unit tests for inspection_drawer lifecycle actions."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hexastack_auth.domain.models import Identity

from hexaqueue_core.domain.cqrs import RerunJobCommand, RerunRunCommand
from hexaqueue_dashboard.adapters.ui.inspection_drawer.actions import (
    _count_non_terminal_downstream_dependents,
    dispatch_lifecycle_action,
)


def test_count_non_terminal_downstream_dependents_empty() -> None:
    """Verify _count_non_terminal_downstream_dependents returns 0 on empty list."""
    assert _count_non_terminal_downstream_dependents("j1", None, []) == 0


@pytest.mark.asyncio
async def test_dispatch_lifecycle_action_rerun_job_and_run() -> None:
    """Verify dispatch_lifecycle_action dispatches RerunJobCommand and RerunRunCommand."""
    pipeline = MagicMock()
    identity = Identity(user_id="alice", roles=frozenset({"admin"}))
    on_mutated = AsyncMock()

    with (
        patch(
            "hexaqueue_dashboard.adapters.ui.inspection_drawer.actions.dispatch_command",
            new_callable=AsyncMock,
        ) as mock_dispatch,
        patch("hexaqueue_dashboard.adapters.ui.inspection_drawer.actions.ui"),
    ):
        await dispatch_lifecycle_action(
            pipeline, identity, "rerun_job", "job-1", on_mutated
        )
        await dispatch_lifecycle_action(
            pipeline,
            identity,
            "rerun_run",
            "run-1",
            on_mutated,
            failed_only=True,
        )

    assert mock_dispatch.await_count == 2
    job_cmd = mock_dispatch.await_args_list[0].args[1]
    run_cmd = mock_dispatch.await_args_list[1].args[1]
    assert isinstance(job_cmd, RerunJobCommand)
    assert job_cmd.job_id == "job-1"
    assert job_cmd.elevate is True
    assert isinstance(run_cmd, RerunRunCommand)
    assert run_cmd.run_id == "run-1"
    assert run_cmd.failed_only is True
    assert run_cmd.elevate is True
