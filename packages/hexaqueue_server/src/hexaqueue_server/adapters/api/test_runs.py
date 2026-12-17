"""Compatibility re-export for distributed test slice REST API endpoints."""

from hexaqueue_server.adapters.api.test_slices import (
    SliceOutcomeResponse,
    TestOutcomeRecord,
    TestRunDispatchRequest,
    TestRunDispatchResponse,
    TestSliceDispatch,
    create_test_runs_router,
    get_worker_semaphore,
)

__all__ = [
    "create_test_runs_router",
    "get_worker_semaphore",
    "SliceOutcomeResponse",
    "TestOutcomeRecord",
    "TestRunDispatchRequest",
    "TestRunDispatchResponse",
    "TestSliceDispatch",
]
