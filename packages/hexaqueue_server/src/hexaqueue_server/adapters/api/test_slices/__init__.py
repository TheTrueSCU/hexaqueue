"""Distributed test slice execution REST API endpoints."""

from hexaqueue_core.domain.lease import (
    SliceOutcomeResponse,
    TestOutcomeRecord,
    TestSliceDispatch,
)
from hexaqueue_server.adapters.api.test_slices.router import (
    TestRunDispatchRequest,
    TestRunDispatchResponse,
    _dispatch_local_slices,
    _dispatch_remote_slices,
    _execute_slice,
    _wait_for_completion_or_disconnect,
    create_test_runs_router,
    get_worker_semaphore,
)
from hexaqueue_server.adapters.api.test_slices.workspace import (
    _build_slice_cmd,
    _cleanup_session_workspace,
    _extract_collateral_workspace,
    _fetch_git_target,
    _prepare_session_workspace,
    _sync_workspace_environment,
)

__all__ = [
    "_build_slice_cmd",
    "_cleanup_session_workspace",
    "_dispatch_local_slices",
    "_dispatch_remote_slices",
    "_execute_slice",
    "_extract_collateral_workspace",
    "_fetch_git_target",
    "_prepare_session_workspace",
    "_sync_workspace_environment",
    "_wait_for_completion_or_disconnect",
    "create_test_runs_router",
    "get_worker_semaphore",
    "SliceOutcomeResponse",
    "TestOutcomeRecord",
    "TestRunDispatchRequest",
    "TestRunDispatchResponse",
    "TestSliceDispatch",
]
