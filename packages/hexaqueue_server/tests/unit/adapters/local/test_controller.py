"""Tests for LocalSchedulerControllerAdapter."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from hexastack_core.ports.notification import NotificationPort

from hexaqueue_collateral.ports.service import CollateralServicePort
from hexaqueue_core.adapters.coordination.in_memory import InMemoryLeaderElectionAdapter
from hexaqueue_core.adapters.queue.in_memory import InMemoryJobQueueAdapter
from hexaqueue_core.domain.collateral import CollateralBundle
from hexaqueue_core.domain.config import ExecutionMode
from hexaqueue_core.domain.dag import DependencyCycleError
from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.freetier import (
    GCP_ALWAYS_FREE_PROFILE,
    LOCAL_FREE_TIER_PROFILE,
    FreeTierGovernor,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lease import SliceReportPayload
from hexaqueue_core.domain.lifecycle import (
    JobState,
    RunOutcome,
    RunState,
    TerminalOutcome,
)
from hexaqueue_core.domain.node import (
    ComputeNodeProfile,
    NodeHealthState,
    NodeProvisioningTier,
)
from hexaqueue_core.domain.notification import (
    NotificationPolicy,
    NotificationTrigger,
)
from hexaqueue_core.domain.resources import ResourceRequirements
from hexaqueue_core.domain.retry import JobRetryPolicy
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_core.domain.telemetry import NodeTelemetryPulse
from hexaqueue_core.infra.notification import NotificationDispatcher
from hexaqueue_monitor.adapters.ledger import InMemoryBudgetLedgerAdapter
from hexaqueue_monitor.adapters.local import LocalClusterMonitorAdapter
from hexaqueue_monitor.adapters.rates import NormalizedCostRateModelAdapter
from hexaqueue_server.adapters.local import LocalSchedulerControllerAdapter
from hexaqueue_server.adapters.storage.in_memory import InMemorySchedulerStorageAdapter
from hexaqueue_server.domain.lease_coordinator import SliceLeaseCoordinator
from hexaqueue_server.domain.models import RunSubmission


@pytest.mark.asyncio
async def test_local_scheduler_controller_dag_flow() -> None:
    """Verify DAG submission, readiness enqueueing, outcome progression, and completion."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-dag", name="dag-run")
    j1 = JobSpec(id="j1", run_id=run.id, name="job-1", command="echo", args=["1"])
    j2 = JobSpec(id="j2", run_id=run.id, name="job-2", command="echo", args=["2"])

    submission = RunSubmission(
        run_spec=run,
        jobs=[j1, j2],
        dependencies={j2.id: [j1.id]},
    )

    # 1. Submit run
    report = await controller.submit_run(submission)
    assert report.run_id == run.id
    assert report.total_jobs == 2
    assert report.pending_jobs == 2

    # Queue should only have j1 initially (j2 is blocked)
    queued_job = await queue.dequeue(timeout_seconds=0.1)
    assert queued_job is not None
    assert queued_job.id == j1.id

    # Dequeue again should timeout / be None because j2 is not ready
    assert await queue.dequeue(timeout_seconds=0.01) is None

    # 2. Complete j1
    await controller.update_job_outcome(j1.id, TerminalOutcome.COMPLETED)
    j1_status = await controller.get_job(j1.id)
    assert j1_status.state == JobState.DONE
    assert j1_status.outcome == TerminalOutcome.COMPLETED

    # Now j2 should be enqueued
    j2_queued = await queue.dequeue(timeout_seconds=0.1)
    assert j2_queued is not None
    assert j2_queued.id == j2.id

    # 3. Complete j2
    await controller.update_job_outcome(j2.id, TerminalOutcome.COMPLETED)

    # 4. Check run report
    final_report = await controller.get_run_status(run.id)
    assert final_report.state == RunState.DONE
    assert final_report.outcome == RunOutcome.SUCCEEDED
    assert final_report.completed_jobs == 2


@pytest.mark.asyncio
async def test_local_scheduler_controller_cycle_detection() -> None:
    """Verify cycle detection rejects invalid submissions."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-cycle", name="cyclic-run")
    j1 = JobSpec(id="j1", run_id=run.id, name="job-1", command="echo", args=["1"])
    j2 = JobSpec(id="j2", run_id=run.id, name="job-2", command="echo", args=["2"])

    submission = RunSubmission(
        run_spec=run,
        jobs=[j1, j2],
        dependencies={
            j2.id: [j1.id],
            j1.id: [j2.id],
        },
    )

    with pytest.raises(DependencyCycleError):
        await controller.submit_run(submission)


@pytest.mark.asyncio
async def test_local_scheduler_controller_duplicate_run() -> None:
    """Verify duplicate submission raises error."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-dup", name="dup-run")
    j1 = JobSpec(id="j1", run_id=run.id, name="job-1", command="echo", args=["1"])
    submission = RunSubmission(run_spec=run, jobs=[j1])

    await controller.submit_run(submission)
    with pytest.raises(HexaqueueError, match="is already registered"):
        await controller.submit_run(submission)


@pytest.mark.asyncio
async def test_local_scheduler_controller_not_found() -> None:
    """Verify not found errors."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    with pytest.raises(HexaqueueError, match="not found"):
        await controller.get_run_status("non-existent")

    with pytest.raises(HexaqueueError, match="not found"):
        await controller.get_job("non-existent")

    with pytest.raises(HexaqueueError, match="not found"):
        await controller.update_job_outcome("non-existent", TerminalOutcome.COMPLETED)

    with pytest.raises(HexaqueueError, match="not found"):
        await controller.cancel_run("non-existent")


@pytest.mark.asyncio
async def test_local_scheduler_controller_cancel_run() -> None:
    """Verify run cancellation cancels pending/uncompleted jobs."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-cancel", name="cancel-run")
    j1 = JobSpec(id="j1", run_id=run.id, name="job-1", command="echo", args=["1"])
    j2 = JobSpec(id="j2", run_id=run.id, name="job-2", command="echo", args=["2"])

    submission = RunSubmission(
        run_spec=run,
        jobs=[j1, j2],
        dependencies={j2.id: [j1.id]},
    )

    await controller.submit_run(submission)
    report = await controller.cancel_run(run.id)
    assert report.state == RunState.DONE
    assert report.outcome == RunOutcome.CANCELLED

    j1_spec = await controller.get_job(j1.id)
    assert j1_spec.state == JobState.DONE
    assert j1_spec.outcome == TerminalOutcome.CANCELLED


@pytest.mark.asyncio
async def test_local_scheduler_controller_failed_job() -> None:
    """Verify job failure handling."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-fail", name="fail-run")
    j1 = JobSpec(id="j1", run_id=run.id, name="job-1", command="echo", args=["1"])
    submission = RunSubmission(run_spec=run, jobs=[j1])

    await controller.submit_run(submission)
    await controller.update_job_outcome(
        j1.id, TerminalOutcome.FAILED, reason="Non-zero exit"
    )

    report = await controller.get_run_status(run.id)
    assert report.state == RunState.DONE
    assert report.outcome == RunOutcome.FAILED
    assert report.failed_jobs == 1


@pytest.mark.asyncio
async def test_controller_error_handling() -> None:
    """Verify controller raises errors on unknown job or run IDs."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    with pytest.raises(HexaqueueError, match="Run with ID 'unknown' not found"):
        await controller.get_run_status("unknown")

    with pytest.raises(HexaqueueError, match="Job with ID 'unknown' not found"):
        await controller.get_job("unknown")

    with pytest.raises(HexaqueueError, match="Job with ID 'unknown' not found"):
        await controller.update_job_outcome("unknown", TerminalOutcome.COMPLETED)


@pytest.mark.asyncio
async def test_local_scheduler_controller_notifications_submit_and_complete() -> None:
    """Verify notification dispatcher triggers upon run submission, job completion, and run completion."""
    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True
    dispatcher = NotificationDispatcher(notification_port=mock_port)

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        notification_dispatcher=dispatcher,
    )

    policy = NotificationPolicy(
        targets=["slack://deployments"],
        triggers=NotificationTrigger.SUBMITTED | NotificationTrigger.COMPLETED,
    )

    run = RunSpec(
        id="run-notif-1",
        name="notif-run",
        notifications=[policy],
    )
    j1 = JobSpec(
        id="j1",
        run_id=run.id,
        name="job-1",
        command="echo",
        args=["1"],
        notifications=[policy],
    )

    submission = RunSubmission(run_spec=run, jobs=[j1])

    # 1. Submit run -> triggers SUBMITTED on run
    res_submit = await controller.submit_run(submission)
    assert res_submit.run_id == run.id
    assert mock_port.notify.call_count == 1
    call_args_run = mock_port.notify.call_args[1]
    title_submit = call_args_run["title"]
    assert "SUBMITTED" in title_submit
    assert run.name in title_submit

    mock_port.notify.reset_mock()

    # 2. Complete j1 -> triggers COMPLETED on job AND COMPLETED on run
    await controller.update_job_outcome(j1.id, TerminalOutcome.COMPLETED)
    assert mock_port.notify.call_count == 2
    first_call = mock_port.notify.call_args_list[0][1]
    second_call = mock_port.notify.call_args_list[1][1]
    job_title = first_call["title"]
    run_title = second_call["title"]
    assert "COMPLETED" in job_title
    assert j1.name in job_title
    assert "COMPLETED" in run_title
    assert run.name in run_title
    assert "**Completed Jobs:** 1" in second_call["body"]
    assert "**Failed Jobs:** 0" in second_call["body"]


@pytest.mark.asyncio
async def test_local_scheduler_controller_notifications_job_failure() -> None:
    """Verify notification dispatcher triggers upon job failure and run failure."""
    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True
    dispatcher = NotificationDispatcher(notification_port=mock_port)

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        notification_dispatcher=dispatcher,
    )

    policy = NotificationPolicy(
        targets=["pagerduty://service-1"],
        triggers=NotificationTrigger.ERRORS,
    )

    run = RunSpec(
        id="run-notif-fail",
        name="fail-run",
        notifications=[policy],
    )
    j1 = JobSpec(
        id="j1-fail",
        run_id=run.id,
        name="job-fail",
        command="exit 1",
        notifications=[policy],
    )

    submission = RunSubmission(run_spec=run, jobs=[j1])
    await controller.submit_run(submission)
    mock_port.notify.reset_mock()

    # Complete j1 with failure -> triggers FAILED on job and FAILED on run
    await controller.update_job_outcome(
        j1.id, TerminalOutcome.FAILED, reason="Non-zero exit status 1"
    )
    assert mock_port.notify.call_count == 2
    job_call = mock_port.notify.call_args_list[0][1]
    run_call = mock_port.notify.call_args_list[1][1]
    job_title = job_call["title"]
    run_title = run_call["title"]
    assert "FAILED" in job_title
    assert j1.name in job_title
    assert "FAILED" in run_title
    assert run.name in run_title
    assert "**Completed Jobs:** 0" in run_call["body"]
    assert "**Failed Jobs:** 1" in run_call["body"]


@pytest.mark.asyncio
async def test_local_scheduler_controller_notifications_cancel_run() -> None:
    """Verify notification dispatcher triggers CANCELLED events on cancel_run."""
    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True
    dispatcher = NotificationDispatcher(notification_port=mock_port)

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        notification_dispatcher=dispatcher,
    )

    policy = NotificationPolicy(
        targets=["discord://webhook"],
        triggers=NotificationTrigger.CANCELLED,
    )

    run = RunSpec(
        id="run-notif-cancel",
        name="cancel-run",
        notifications=[policy],
    )
    j1 = JobSpec(
        id="j1-cancel",
        run_id=run.id,
        name="job-cancel",
        command="sleep 10",
        notifications=[policy],
    )

    submission = RunSubmission(run_spec=run, jobs=[j1])
    await controller.submit_run(submission)
    mock_port.notify.reset_mock()

    # Cancel run -> triggers CANCELLED on pending job j1 AND CANCELLED on run
    res_cancel = await controller.cancel_run(run.id)
    assert res_cancel.outcome == RunOutcome.CANCELLED
    assert mock_port.notify.call_count == 2
    job_call = mock_port.notify.call_args_list[0][1]
    run_call = mock_port.notify.call_args_list[1][1]
    job_title = job_call["title"]
    run_title = run_call["title"]
    assert "CANCELLED" in job_title
    assert j1.name in job_title
    assert "CANCELLED" in run_title
    assert run.name in run_title


@pytest.mark.asyncio
async def test_local_scheduler_controller_list_jobs() -> None:
    """Verify list_jobs retrieves all registered jobs."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-list", name="list-run")
    j1 = JobSpec(id="j1", run_id=run.id, name="job-1", command="echo", args=["1"])
    j2 = JobSpec(id="j2", run_id=run.id, name="job-2", command="echo", args=["2"])
    submission = RunSubmission(run_spec=run, jobs=[j1, j2])

    await controller.submit_run(submission)
    all_jobs = await controller.list_jobs()
    job_ids = {j.id for j in all_jobs}
    assert job_ids == {"j1", "j2"}


@pytest.mark.asyncio
async def test_local_scheduler_controller_free_tier_gpu_blocking() -> None:
    """Verify GPU requests are blocked with FREE_TIER_CAPACITY_EXCEEDED."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        mode=ExecutionMode.FREE_TIER,
    )

    run = RunSpec(id="run-free-gpu", name="free-gpu-run")
    j_gpu = JobSpec(
        id="j-gpu",
        run_id=run.id,
        name="gpu-training",
        command="torchrun",
        resources=ResourceRequirements(gpus=1),
    )
    submission = RunSubmission(run_spec=run, jobs=[j_gpu])

    report = await controller.submit_run(submission)
    assert report.state == RunState.BLOCKED
    assert report.failed_jobs == 1
    assert report.free_tier_active is True
    assert report.burn_report is not None

    stored_job = await controller.get_job(j_gpu.id)
    assert stored_job.state == JobState.BLOCKED
    assert stored_job.outcome is None
    assert stored_job.status.reason is not None
    assert "FREE_TIER_CAPACITY_EXCEEDED" in stored_job.status.reason
    assert "strictly allows 0 GPUs" in stored_job.status.reason

    dequeued = await queue.dequeue(timeout_seconds=0.05)
    assert dequeued is None


@pytest.mark.asyncio
async def test_local_scheduler_controller_free_tier_region_and_cpu_blocking() -> None:
    """Verify invalid region and CPU caps are blocked, causing downstream cascading blocks."""
    queue = InMemoryJobQueueAdapter()
    governor = FreeTierGovernor(profile=GCP_ALWAYS_FREE_PROFILE)
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        governor=governor,
    )

    run = RunSpec(id="run-gcp-free", name="gcp-free-run")
    j1_bad_region = JobSpec(
        id="j1-region",
        run_id=run.id,
        name="job-bad-region",
        command="echo",
        tags=["region:eu-west-1"],
    )
    j2_bad_cpu = JobSpec(
        id="j2-cpu",
        run_id=run.id,
        name="job-bad-cpu",
        command="echo",
        resources=ResourceRequirements(cpus=8),
    )
    j3_dependent = JobSpec(
        id="j3-downstream",
        run_id=run.id,
        name="job-downstream",
        command="echo",
        tags=["region:us-central1"],
    )

    submission = RunSubmission(
        run_spec=run,
        jobs=[j1_bad_region, j2_bad_cpu, j3_dependent],
        dependencies={j3_dependent.id: [j1_bad_region.id]},
    )

    report = await controller.submit_run(submission)
    assert report.state == RunState.BLOCKED
    assert report.failed_jobs == 3
    assert report.free_tier_active is True

    stored_j1 = await controller.get_job(j1_bad_region.id)
    assert stored_j1.state == JobState.BLOCKED
    assert stored_j1.status.reason is not None
    assert "is not eligible for free-tier execution" in stored_j1.status.reason

    stored_j2 = await controller.get_job(j2_bad_cpu.id)
    assert stored_j2.state == JobState.BLOCKED
    assert stored_j2.status.reason is not None
    assert "exceeding Google Cloud (GCP) Always Free" in stored_j2.status.reason

    stored_j3 = await controller.get_job(j3_dependent.id)
    assert stored_j3.state == JobState.BLOCKED
    assert stored_j3.status.reason is not None
    assert "Upstream prerequisite task failed" in stored_j3.status.reason


@pytest.mark.asyncio
async def test_local_scheduler_controller_free_tier_burn_report() -> None:
    """Verify burn meter metrics report active allocations under Free-Tier Mode."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        mode=ExecutionMode.FREE_TIER,
    )

    run = RunSpec(id="run-valid-free", name="valid-free-run")
    j1 = JobSpec(
        id="j1-valid",
        run_id=run.id,
        name="job-valid",
        command="echo",
        resources=ResourceRequirements(cpus=1, ram_mb=1024),
    )
    submission = RunSubmission(run_spec=run, jobs=[j1])

    report = await controller.submit_run(submission)
    assert report.free_tier_active is True
    assert report.burn_report is not None
    burn = report.burn_report
    assert burn.allocated_cpus == 1
    assert burn.allocated_ram_mb == 1024
    assert burn.is_throttled is False
    assert burn.profile_name == LOCAL_FREE_TIER_PROFILE.name


@pytest.mark.asyncio
async def test_local_scheduler_controller_hold_and_release_job() -> None:
    """Verify hold_job blocks pending job and release_job enqueues it back."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-hold", name="hold-run")
    j1 = JobSpec(id="j1-hold", run_id=run.id, name="job-hold", command="echo")
    submission = RunSubmission(run_spec=run, jobs=[j1])
    await controller.submit_run(submission)

    # Hold job
    held = await controller.hold_job(j1.id)
    res_held_state = held.state
    assert res_held_state == JobState.BLOCKED

    # Re-holding already blocked job should return current spec
    reheld = await controller.hold_job(j1.id)
    res_reheld_state = reheld.state
    assert res_reheld_state == JobState.BLOCKED

    # Release job
    released = await controller.release_job(j1.id)
    res_rel_state = released.state
    assert res_rel_state == JobState.PENDING

    # Release again
    re_rel = await controller.release_job(j1.id)
    res_re_rel_state = re_rel.state
    assert res_re_rel_state == JobState.PENDING


@pytest.mark.asyncio
async def test_local_scheduler_controller_cancel_job() -> None:
    """Verify cancel_job sets CANCELLED outcome and removes job from queue."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-cancel", name="cancel-run")
    j1 = JobSpec(id="j1-cancel", run_id=run.id, name="job-cancel", command="echo")
    submission = RunSubmission(run_spec=run, jobs=[j1])
    await controller.submit_run(submission)

    cancelled = await controller.cancel_job(j1.id)
    res_state = cancelled.state
    res_outcome = cancelled.outcome
    assert res_state == JobState.DONE
    assert res_outcome == TerminalOutcome.CANCELLED

    # Cancelling non-existent job raises HexaqueueError
    with pytest.raises(HexaqueueError, match="not found"):
        await controller.cancel_job("non-existent")

    with pytest.raises(HexaqueueError, match="not found"):
        await controller.hold_job("non-existent")

    with pytest.raises(HexaqueueError, match="not found"):
        await controller.release_job("non-existent")


@pytest.mark.asyncio
async def test_local_scheduler_controller_mode_and_governor_initialization() -> None:
    """Verify cluster execution mode and governor initialization behavior."""
    queue = InMemoryJobQueueAdapter()

    # 1. No governor and DEVELOPMENT mode -> stays DEVELOPMENT, governor is None
    c_dev = LocalSchedulerControllerAdapter(
        queue=queue,
        governor=None,
        mode=ExecutionMode.DEVELOPMENT,
    )
    assert c_dev._mode == ExecutionMode.DEVELOPMENT
    assert c_dev._governor is None

    # 2. Governor provided with DEVELOPMENT mode -> promoted to FREE_TIER
    gov = FreeTierGovernor()
    c_promoted = LocalSchedulerControllerAdapter(
        queue=queue,
        governor=gov,
        mode=ExecutionMode.DEVELOPMENT,
    )
    assert c_promoted._mode == ExecutionMode.FREE_TIER
    assert c_promoted._governor is gov


@pytest.mark.asyncio
async def test_local_scheduler_controller_production_mode_ignores_free_tier() -> None:
    """Verify PRODUCTION mode disables free tier evaluation even if governor is passed."""
    queue = InMemoryJobQueueAdapter()
    gov = FreeTierGovernor()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        governor=gov,
        mode=ExecutionMode.PRODUCTION,
    )
    assert controller._mode == ExecutionMode.PRODUCTION

    run = RunSpec(id="run-prod", name="prod-run")
    j1 = JobSpec(
        id="j1-prod",
        run_id=run.id,
        name="job-prod",
        command="echo",
        resources=ResourceRequirements(gpus=4),  # Exceeds free tier limits
    )
    submission = RunSubmission(run_spec=run, jobs=[j1])

    # Direct check of _evaluate_free_tier_violations
    violations = controller._evaluate_free_tier_violations([j1])
    assert violations == {}

    report = await controller.submit_run(submission)
    assert report.free_tier_active is False
    assert report.burn_report is None
    assert report.state == RunState.RUNNING


@pytest.mark.asyncio
async def test_local_scheduler_controller_multi_hop_dag_failure_cascade() -> None:
    """Verify failure of root job cascades across multi-hop dependencies (A -> B -> C)."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-cascade", name="cascade-run")
    j_a = JobSpec(id="ja", run_id=run.id, name="job-a", command="echo a")
    j_b = JobSpec(id="jb", run_id=run.id, name="job-b", command="echo b")
    j_c = JobSpec(id="jc", run_id=run.id, name="job-c", command="echo c")

    submission = RunSubmission(
        run_spec=run,
        jobs=[j_c, j_b, j_a],
        dependencies={
            j_b.id: [j_a.id],
            j_c.id: [j_b.id],
        },
    )
    await controller.submit_run(submission)

    # Fail root job ja -> should cascade and mark jb and jc as BLOCKED
    await controller.update_job_outcome(j_a.id, TerminalOutcome.FAILED)

    job_b = await controller.get_job(j_b.id)
    assert job_b.state == JobState.BLOCKED
    assert job_b.status.reason == "Upstream prerequisite task failed"

    job_c = await controller.get_job(j_c.id)
    assert job_c.state == JobState.BLOCKED
    assert job_c.status.reason == "Upstream prerequisite task failed"


@pytest.mark.asyncio
async def test_local_scheduler_controller_release_non_held_job_noop() -> None:
    """Verify release_job on non-held jobs (prereq blocked or pending) is a no-op."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-release-noop", name="noop-run")
    j_a = JobSpec(id="ja-noop", run_id=run.id, name="job-a", command="echo a")
    j_b = JobSpec(id="jb-noop", run_id=run.id, name="job-b", command="echo b")

    submission = RunSubmission(
        run_spec=run,
        jobs=[j_a, j_b],
        dependencies={j_b.id: [j_a.id]},
    )
    await controller.submit_run(submission)

    # 1. Release pending job (ja) -> remains PENDING, not re-enqueued
    res_pending = await controller.release_job(j_a.id)
    assert res_pending.state == JobState.PENDING

    # 2. Fail ja so jb becomes BLOCKED with 'Upstream prerequisite task failed'
    await controller.update_job_outcome(j_a.id, TerminalOutcome.FAILED)
    jb_blocked = await controller.get_job(j_b.id)
    assert jb_blocked.state == JobState.BLOCKED
    assert jb_blocked.status.reason == "Upstream prerequisite task failed"

    # Releasing jb should NOT unblock it because reason != 'Administratively held'
    res_unheld = await controller.release_job(j_b.id)
    assert res_unheld.state == JobState.BLOCKED
    assert res_unheld.status.reason == "Upstream prerequisite task failed"


@pytest.mark.asyncio
async def test_local_scheduler_controller_notifications_job_timed_out() -> None:
    """Verify TIMED_OUT outcome increments failed_jobs in run notification."""
    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True
    dispatcher = NotificationDispatcher(notification_port=mock_port)

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        notification_dispatcher=dispatcher,
    )

    policy = NotificationPolicy(
        targets=["slack://alerts"],
        triggers=NotificationTrigger.ERRORS,
    )

    run = RunSpec(
        id="run-timeout",
        name="timeout-run",
        notifications=[policy],
    )
    j1 = JobSpec(
        id="j1-timeout",
        run_id=run.id,
        name="job-timeout",
        command="sleep 100",
        notifications=[policy],
    )

    submission = RunSubmission(run_spec=run, jobs=[j1])
    await controller.submit_run(submission)
    mock_port.notify.reset_mock()

    await controller.update_job_outcome(
        j1.id, TerminalOutcome.TIMED_OUT, reason="Execution deadline exceeded"
    )
    call_cnt = mock_port.notify.call_count
    assert call_cnt == 2
    run_call = mock_port.notify.call_args_list[1][1]
    assert "**Failed Jobs:** 1" in run_call["body"]
    assert "**Outcome:** `FAILED`" in run_call["body"]
    assert "**Outcome:** `SUCCEEDED`" not in run_call["body"]


@pytest.mark.asyncio
async def test_local_scheduler_controller_standby_leader_rejection() -> None:
    """Verify that standby controller rejects mutation requests until lease is acquired."""
    election = InMemoryLeaderElectionAdapter()
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        leader_election=election,
        controller_id="controller-standby",
    )

    run = RunSpec(id="run-standby-test", name="standby-test")
    j1 = JobSpec(id="j-standby", run_id=run.id, name="job-standby", command="echo")
    submission = RunSubmission(run_spec=run, jobs=[j1])

    # Standby cannot submit run
    with pytest.raises(HexaqueueError) as exc_info:
        await controller.submit_run(submission)
    err_msg = str(exc_info.value)
    assert "operating in standby mode" in err_msg

    # Standby cannot register node
    profile = ComputeNodeProfile(node_id="worker-01")
    with pytest.raises(HexaqueueError):
        await controller.register_node(profile)

    # Acquire leadership
    acq_ok = await election.acquire_leadership(
        "controller-standby", lease_duration_seconds=10.0
    )
    assert acq_ok is True

    # Now mutation succeeds
    rep = await controller.submit_run(submission)
    run_id = rep.run_id
    assert run_id == "run-standby-test"

    reg_res = await controller.register_node(profile)
    assert reg_res is None


@pytest.mark.asyncio
async def test_local_scheduler_controller_node_registration_and_heartbeat() -> None:
    """Verify compute node registration, pulse touching, and list retrieval."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    profile = ComputeNodeProfile(
        node_id="worker-node-alpha", tier=NodeProvisioningTier.STATIC
    )
    await controller.register_node(profile)

    nodes = await controller.list_nodes()
    node_count = len(nodes)
    assert node_count == 1
    node_id = nodes[0].node_id
    assert node_id == "worker-node-alpha"

    # Pulse heartbeat with cached hashes
    updated = await controller.heartbeat_node(
        worker_id="worker-node-alpha",
        active_job_ids=["job-x"],
        cached_collateral_hashes=["hash-123"],
    )
    assert "hash-123" in updated.cached_collateral_hashes
    assert "job-x" in updated.active_job_ids

    # Unregistered heartbeat raises HexaqueueError
    with pytest.raises(HexaqueueError):
        await controller.heartbeat_node(worker_id="unknown-node")


@pytest.mark.asyncio
async def test_local_scheduler_controller_evaluate_node_failures_and_retry() -> None:
    """Verify dead node detection re-enqueues in-flight jobs within max_retries."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-recover", name="recover-run")
    retry_policy = JobRetryPolicy(max_retries=2, initial_backoff_seconds=1.0)
    j1 = JobSpec(
        id="j-recover-1",
        run_id=run.id,
        name="job-recover",
        command="python",
        retry_policy=retry_policy,
        retry_count=0,
    )
    submission = RunSubmission(run_spec=run, jobs=[j1])
    await controller.submit_run(submission)

    # Dequeue and mark as running on worker-dead
    popped = await queue.dequeue()
    assert popped is not None

    # Register worker with old heartbeat (>30s ago)
    old_time = datetime.now(UTC) - timedelta(seconds=45)
    dead_profile = ComputeNodeProfile(
        node_id="worker-dead",
        tier=NodeProvisioningTier.STATIC,
        last_heartbeat_at=old_time,
    )
    await controller.register_node(dead_profile)

    # Assign job to worker-dead and set to RUNNING
    job_ref = await controller.get_job("j-recover-1")
    running_job = job_ref.model_copy(
        update={
            "assigned_worker_id": "worker-dead",
            "status": running_job.status.model_copy(update={"state": JobState.RUNNING})
            if (running_job := job_ref)
            else None,
        }
    )
    controller._jobs["j-recover-1"] = running_job

    # Evaluate node failures
    dead_nodes = await controller.evaluate_node_failures(
        timeout_unhealthy_seconds=15.0,
        timeout_dead_seconds=30.0,
    )
    dead_count = len(dead_nodes)
    assert dead_count == 1
    drained_state = dead_nodes[0].health_state
    assert drained_state == NodeHealthState.DRAINED

    # Check job was retried and re-enqueued
    requeued_job = await queue.dequeue()
    assert requeued_job is not None
    job_id = requeued_job.id
    assert job_id == "j-recover-1"
    retry_cnt = requeued_job.retry_count
    assert retry_cnt == 1
    assigned_worker = requeued_job.assigned_worker_id
    assert assigned_worker is None


@pytest.mark.asyncio
async def test_local_scheduler_controller_evaluate_node_failures_dlq_routing() -> None:
    """Verify dead node failure routes exhausted jobs to DLQ when max_retries exceeded."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    run = RunSpec(id="run-dlq", name="dlq-run")
    retry_policy = JobRetryPolicy(max_retries=1)
    j1 = JobSpec(
        id="j-dlq-1",
        run_id=run.id,
        name="job-dlq",
        command="python",
        retry_policy=retry_policy,
        retry_count=1,  # Exhausted!
    )
    submission = RunSubmission(run_spec=run, jobs=[j1])
    await controller.submit_run(submission)
    await queue.dequeue()

    old_time = datetime.now(UTC) - timedelta(seconds=50)
    dead_profile = ComputeNodeProfile(
        node_id="worker-crash",
        last_heartbeat_at=old_time,
    )
    await controller.register_node(dead_profile)

    job_ref = await controller.get_job("j-dlq-1")
    controller._jobs["j-dlq-1"] = job_ref.model_copy(
        update={
            "assigned_worker_id": "worker-crash",
            "status": job_ref.status.model_copy(update={"state": JobState.RUNNING}),
        }
    )

    # Evaluate failures
    await controller.evaluate_node_failures(
        timeout_unhealthy_seconds=15.0, timeout_dead_seconds=30.0
    )

    # Verify job moved to terminal FAILED
    failed_job = await controller.get_job("j-dlq-1")
    st = failed_job.state
    assert st == JobState.DONE
    out = failed_job.outcome
    assert out == TerminalOutcome.FAILED

    # Verify record in DLQ
    dlq_records = await controller.list_dead_letters()
    dlq_count = len(dlq_records)
    assert dlq_count == 1
    record = dlq_records[0]
    rec_job_id = record.job_id
    assert rec_job_id == "j-dlq-1"
    last_worker = record.last_worker_id
    assert last_worker == "worker-crash"


@pytest.mark.asyncio
async def test_local_scheduler_controller_schedule_placement() -> None:
    """Verify schedule_placement evaluates warm cache affinity and binds job to node."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    # Register cold and warm nodes
    node_cold = ComputeNodeProfile(
        node_id="node-cold", tier=NodeProvisioningTier.STATIC
    )
    node_warm = ComputeNodeProfile(
        node_id="node-warm",
        tier=NodeProvisioningTier.STATIC,
        cached_collateral_hashes=frozenset(["hash-dataset-1"]),
    )
    await controller.register_node(node_cold)
    await controller.register_node(node_warm)

    run = RunSpec(id="run-placement", name="placement-run")
    j1 = JobSpec(
        id="j-place-1",
        run_id=run.id,
        name="job-place",
        command="python",
        collateral_ids=["col-1"],
    )
    submission = RunSubmission(run_spec=run, jobs=[j1])
    await controller.submit_run(submission)

    decision = await controller.schedule_placement(
        job_id="j-place-1",
        collateral_hash_map={"col-1": "hash-dataset-1"},
    )
    sel_id = decision.selected_node_id
    assert sel_id == "node-warm"
    assert decision.warm_hits == 1

    # Verify job state updated to PROVISIONING and bound to node
    updated_job = await controller.get_job("j-place-1")
    worker = updated_job.assigned_worker_id
    assert worker == "node-warm"
    state = updated_job.state
    assert state == JobState.PROVISIONING


@pytest.mark.asyncio
async def test_local_scheduler_controller_schedule_placement_collateral_lifecycle() -> (
    None
):
    """Verify schedule_placement resolves hashes, pins bundles, and unpins on completion."""
    mock_collateral = AsyncMock(spec=CollateralServicePort)
    dummy_checksum = "a" * 64
    bundle = CollateralBundle(
        id="col-alpha",
        job_id="job-col-1",
        filename="weights.bin",
        sha256_checksum=dummy_checksum,
        staging_uri="file:///tmp/quarantine/col-alpha/weights.bin",
        size_bytes=1024,
    )
    mock_collateral.get_bundle.return_value = bundle
    mock_collateral.pin_bundle.return_value = bundle
    mock_collateral.unpin_bundle.return_value = bundle

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        collateral_service=mock_collateral,
    )

    node_warm = ComputeNodeProfile(
        node_id="worker-warm",
        tier=NodeProvisioningTier.STATIC,
        cached_collateral_hashes=frozenset([dummy_checksum]),
    )
    await controller.register_node(node_warm)

    run = RunSpec(id="run-col-life", name="col-life-run")
    job = JobSpec(
        id="job-col-1",
        run_id=run.id,
        name="job-weights",
        command="python eval.py",
        collateral_ids=["col-alpha"],
    )
    submission = RunSubmission(run_spec=run, jobs=[job])
    await controller.submit_run(submission)

    # 1. Placement without explicit hash_map -> auto-resolves via collateral_service and pins
    decision = await controller.schedule_placement(job_id="job-col-1")
    sel_id = decision.selected_node_id
    assert sel_id == "worker-warm"
    warm_count = decision.warm_hits
    assert warm_count == 1
    mock_collateral.get_bundle.assert_awaited_once_with("col-alpha")
    mock_collateral.pin_bundle.assert_awaited_once_with("col-alpha")

    # 2. Terminal completion unpins collateral
    await controller.update_job_outcome(
        "job-col-1", TerminalOutcome.COMPLETED, reason="Done"
    )
    mock_collateral.unpin_bundle.assert_awaited_once_with("col-alpha")


@pytest.mark.asyncio
async def test_local_scheduler_controller_cancel_unpins_collateral() -> None:
    """Verify job and run cancellation cleanly unpins pinned collateral bundles."""
    mock_collateral = AsyncMock(spec=CollateralServicePort)
    bundle = CollateralBundle(
        id="col-cancel",
        job_id="j-c1",
        filename="data.tar.gz",
        sha256_checksum="b" * 64,
        staging_uri="file:///tmp/quarantine/col-cancel/data.tar.gz",
        size_bytes=2048,
    )
    mock_collateral.get_bundle.return_value = bundle

    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        collateral_service=mock_collateral,
    )

    run1 = RunSpec(id="run-c1", name="cancel-job-run")
    job1 = JobSpec(
        id="j-c1",
        run_id=run1.id,
        name="job-c1",
        command="sleep 10",
        collateral_ids=["col-cancel"],
    )
    await controller.submit_run(RunSubmission(run_spec=run1, jobs=[job1]))

    # Cancel job unpins
    res_cancel_job = await controller.cancel_job("j-c1")
    st1 = res_cancel_job.state
    assert st1 == JobState.DONE
    mock_collateral.unpin_bundle.assert_awaited_once_with("col-cancel")

    mock_collateral.reset_mock()

    # Cancel run unpins
    run2 = RunSpec(id="run-c2", name="cancel-run-run")
    job2 = JobSpec(
        id="j-c2",
        run_id=run2.id,
        name="job-c2",
        command="sleep 10",
        collateral_ids=["col-cancel"],
    )
    await controller.submit_run(RunSubmission(run_spec=run2, jobs=[job2]))

    res_cancel_run = await controller.cancel_run("run-c2")
    out = res_cancel_run.outcome
    assert out == RunOutcome.CANCELLED
    mock_collateral.unpin_bundle.assert_awaited_once_with("col-cancel")


@pytest.mark.asyncio
async def test_local_scheduler_budget_reservation_and_settlement() -> None:
    """Verify budget reservation on schedule_placement and settlement on completion/preemption."""
    queue = InMemoryJobQueueAdapter()
    ledger = InMemoryBudgetLedgerAdapter(initial_balances={"tenant-sched": 500.0})
    cost_model = NormalizedCostRateModelAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        budget_port=ledger,
        cost_model=cost_model,
    )

    node = ComputeNodeProfile(node_id="worker-b1")
    await controller.register_node(node)

    run = RunSpec(id="run-b1", name="budget-run")
    job = JobSpec(
        id="job-b1",
        run_id=run.id,
        name="task-b1",
        command="python train.py",
        resources=ResourceRequirements(cpus=4, ram_mb=16384, walltime_seconds=3600),
        tags=["provider:aws", "tenant:tenant-sched"],
    )
    await controller.submit_run(RunSubmission(run_spec=run, jobs=[job]))

    # Placement places budget hold
    decision = await controller.schedule_placement("job-b1")
    sel_node = decision.selected_node_id
    assert sel_node == "worker-b1"

    # Verify hold is active
    account_held = await ledger.get_account("tenant-sched")
    held = account_held.active_holds_total
    assert held > 0.0

    # Job is preempted: settle incremental slice
    await controller.update_job_outcome(
        job_id="job-b1",
        outcome=TerminalOutcome.PREEMPTED,
        consumed_credits=1.5,
    )
    account_preempt = await ledger.get_account("tenant-sched")
    settled_preempt = account_preempt.settled_total
    assert settled_preempt == 1.5

    # Job finishes: settle final without double counting
    await controller.update_job_outcome(
        job_id="job-b1",
        outcome=TerminalOutcome.COMPLETED,
        consumed_credits=4.0,
    )
    account_final = await ledger.get_account("tenant-sched")
    final_settled = account_final.settled_total
    final_held = account_final.active_holds_total
    assert final_settled == 4.0
    assert final_held == 0.0


@pytest.mark.asyncio
async def test_local_scheduler_budget_cancellation_zero_run_vs_partial() -> None:
    """Verify zero-run cancellation returns 100% of held credits, while partial run settles."""
    queue = InMemoryJobQueueAdapter()
    ledger = InMemoryBudgetLedgerAdapter(initial_balances={"tenant-cancel": 1000.0})
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        budget_port=ledger,
    )

    node = ComputeNodeProfile(node_id="worker-c1")
    await controller.register_node(node)

    # 1. Zero-run cancellation (job in PENDING when cancelled)
    run1 = RunSpec(id="run-zero", name="zero-run")
    job1 = JobSpec(
        id="job-zero",
        run_id=run1.id,
        name="task-zero",
        command="sleep 100",
        tags=["tenant:tenant-cancel"],
    )
    await controller.submit_run(RunSubmission(run_spec=run1, jobs=[job1]))
    await controller.schedule_placement("job-zero")

    # Cancel while walltime is 0 / pending
    res_cancel = await controller.cancel_job("job-zero")
    cancel_state = res_cancel.state
    assert cancel_state == JobState.DONE

    account_after_zero = await ledger.get_account("tenant-cancel")
    avail_zero = account_after_zero.available_balance
    held_zero = account_after_zero.active_holds_total
    settled_zero = account_after_zero.settled_total
    assert avail_zero == 1000.0
    assert held_zero == 0.0
    assert settled_zero == 0.0

    # 2. Partial-run cancellation (running with walltime > 0)
    run2 = RunSpec(id="run-part", name="part-run")
    job2 = JobSpec(
        id="job-part",
        run_id=run2.id,
        name="task-part",
        command="sleep 100",
        tags=["tenant:tenant-cancel"],
    )
    await controller.submit_run(RunSubmission(run_spec=run2, jobs=[job2]))
    await controller.schedule_placement("job-part")

    await controller.update_job_outcome(
        job_id="job-part",
        outcome=TerminalOutcome.CANCELLED,
        walltime_seconds=120.0,
        consumed_credits=3.5,
    )

    account_after_part = await ledger.get_account("tenant-cancel")
    avail_part = account_after_part.available_balance
    held_part = account_after_part.active_holds_total
    settled_part = account_after_part.settled_total
    assert avail_part == 996.5
    assert held_part == 0.0
    assert settled_part == 3.5


@pytest.mark.asyncio
async def test_local_scheduler_budget_exhausted_blocks_placement() -> None:
    """Verify job placement transitions to BLOCKED when tenant balance is insufficient."""
    queue = InMemoryJobQueueAdapter()
    ledger = InMemoryBudgetLedgerAdapter(initial_balances={"tenant-poor": 0.05})
    cost_model = NormalizedCostRateModelAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        budget_port=ledger,
        cost_model=cost_model,
    )

    node = ComputeNodeProfile(node_id="worker-p1")
    await controller.register_node(node)

    run = RunSpec(id="run-p1", name="poor-run")
    job = JobSpec(
        id="job-p1",
        run_id=run.id,
        name="task-p1",
        command="python heavy.py",
        resources=ResourceRequirements(cpus=4, ram_mb=16384, walltime_seconds=3600),
        tags=["provider:aws", "tenant:tenant-poor"],
    )
    await controller.submit_run(RunSubmission(run_spec=run, jobs=[job]))

    decision = await controller.schedule_placement("job-p1")
    sel_node = decision.selected_node_id
    reason = decision.reason
    assert sel_node is None
    assert reason == "BUDGET_EXHAUSTED"

    stored_job = await controller.get_job("job-p1")
    job_st = stored_job.state
    job_reason = stored_job.status.reason
    assert job_st == JobState.BLOCKED
    assert job_reason == "BUDGET_EXHAUSTED"


@pytest.mark.asyncio
async def test_local_scheduler_heartbeat_forwarding_to_monitor() -> None:
    """Verify worker node heartbeats forward telemetry pulses to ClusterMonitorPort."""
    queue = InMemoryJobQueueAdapter()
    monitor = LocalClusterMonitorAdapter()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        cluster_monitor=monitor,
    )

    node = ComputeNodeProfile(node_id="worker-m1")
    await controller.register_node(node)

    pulse = NodeTelemetryPulse(
        worker_id="worker-m1",
        cpu_utilization_pct=42.5,
        memory_used_mb=4096,
        memory_total_mb=16384,
        scratch_used_mb=500,
        scratch_total_mb=50000,
        active_jobs=2,
    )
    await controller.heartbeat_node(worker_id="worker-m1", pulse=pulse)

    recorded_pulse = await monitor.get_node_pulse("worker-m1")
    assert recorded_pulse is not None
    rec_cpu = recorded_pulse.cpu_utilization_pct
    rec_jobs = recorded_pulse.active_jobs
    assert rec_cpu == 42.5
    assert rec_jobs == 2


@pytest.mark.asyncio
async def test_scheduler_memento_and_speculative_placement_zero_leak() -> None:
    """Verify speculative placement simulation produces forecasts with zero state leaks."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    node = ComputeNodeProfile(
        node_id="worker-node-1",
        tier=NodeProvisioningTier.STATIC,
        health_state=NodeHealthState.HEALTHY,
    )
    await controller.register_node(node)

    # Initial snapshot
    memento_before = controller.create_memento()

    candidates = [
        JobSpec(
            id=f"candidate-{i}",
            run_id="run-sim",
            name=f"sim-job-{i}",
            command="echo sim",
            resources=ResourceRequirements(cpus=1, ram_mb=1024),
        )
        for i in range(2)
    ]

    report = await controller.simulate_placement(candidates)
    sched = report.all_schedulable
    assert sched is True
    cnt = len(report.items)
    assert cnt == 2

    # Verify cluster state after simulation is 100% identical to before
    memento_after = controller.create_memento()
    assert memento_before.jobs == memento_after.jobs
    assert memento_before.nodes == memento_after.nodes
    assert memento_before.runs == memento_after.runs
    assert memento_before.job_reservations == memento_after.job_reservations


@pytest.mark.asyncio
async def test_dag_rewind_partial_recovery() -> None:
    """Verify DAG rewind resets targeted tasks and downstream dependents while preserving upstream results."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)

    # DAG: A -> B -> C; A -> D
    job_a = JobSpec(id="job-a", run_id="run-rewind", name="task-a", command="echo A")
    job_b = JobSpec(id="job-b", run_id="run-rewind", name="task-b", command="echo B")
    job_c = JobSpec(id="job-c", run_id="run-rewind", name="task-c", command="echo C")
    job_d = JobSpec(id="job-d", run_id="run-rewind", name="task-d", command="echo D")

    run = RunSpec(id="run-rewind", name="rewind-pipeline")
    submission = RunSubmission(
        run_spec=run,
        jobs=[job_a, job_b, job_c, job_d],
        dependencies={
            "job-b": ["job-a"],
            "job-c": ["job-b"],
            "job-d": ["job-a"],
        },
    )
    await controller.submit_run(submission)

    # Complete A and D, fail B
    await controller.update_job_outcome("job-a", TerminalOutcome.COMPLETED)
    await controller.update_job_outcome("job-d", TerminalOutcome.COMPLETED)
    await controller.update_job_outcome("job-b", TerminalOutcome.FAILED)

    # State before rewind
    st_b = (await controller.get_job("job-b")).outcome
    assert st_b == TerminalOutcome.FAILED

    # Rewind targeting only B
    report = await controller.rewind_run("run-rewind", target_job_ids=["job-b"])
    rewound = report.rewound_job_ids
    assert rewound == ["job-b", "job-c"]
    re_enqueued = report.re_enqueued_job_ids
    assert re_enqueued == ["job-b"]
    unaffected = report.unaffected_job_ids
    assert sorted(unaffected) == ["job-a", "job-d"]

    # Verify B is now PENDING and has no failed outcome
    job_b_updated = await controller.get_job("job-b")
    outcome_b = job_b_updated.outcome
    state_b = job_b_updated.state
    assert outcome_b is None
    assert state_b == JobState.PENDING

    # Verify A remains COMPLETED
    job_a_current = await controller.get_job("job-a")
    outcome_a = job_a_current.outcome
    assert outcome_a == TerminalOutcome.COMPLETED


@pytest.mark.asyncio
async def test_local_controller_integrated_with_lease_coordinator() -> None:
    """Verify LocalSchedulerControllerAdapter dispatches jobs into SliceLeaseCoordinator."""
    queue = InMemoryJobQueueAdapter()
    coord = SliceLeaseCoordinator()
    controller = LocalSchedulerControllerAdapter(
        queue=queue,
        lease_coordinator=coord,
    )
    coord.set_controller(controller)

    job1 = JobSpec(id="job-1", run_id="run-pipeline", name="task-1", command="echo 1")
    job2 = JobSpec(id="job-2", run_id="run-pipeline", name="task-2", command="echo 2")
    run = RunSpec(id="run-pipeline", name="test-pipeline")
    submission = RunSubmission(
        run_spec=run,
        jobs=[job1, job2],
        dependencies={"job-2": ["job-1"]},
    )
    await controller.submit_run(submission)

    # Initial job is enqueued in lease coordinator
    pending_count = coord.pending_count
    assert pending_count == 1

    # Worker leases job1
    lease1 = await coord.lease_slice("worker-w1")
    assert lease1 is not None
    assert lease1.task.slice_id == "job-1"
    assert lease1.task.command == "echo 1"

    # While leased, job1 is RUNNING and run_status reports running_jobs == 1
    j1_leased = await controller.get_job("job-1")
    assert j1_leased.state == JobState.RUNNING
    assert j1_leased.assigned_worker_id == "worker-w1"
    mid_status = await controller.get_run_status("run-pipeline")
    assert mid_status.running_jobs == 1
    assert mid_status.pending_jobs == 1

    # Verify mark_job_pending transitions back to PENDING
    await controller.mark_job_pending("job-1", reason="reclaimed")
    j1_reclaimed = await controller.get_job("job-1")
    assert j1_reclaimed.state == JobState.PENDING
    assert j1_reclaimed.assigned_worker_id is None
    await controller.mark_job_running("job-1", "worker-w1")

    # Calling mark_job_running / mark_job_pending on missing job is a safe no-op
    await controller.mark_job_running("job-missing", "worker-w1")
    await controller.mark_job_pending("job-missing")

    # Worker reports completion of job1
    report1 = SliceReportPayload(
        lease_id=lease1.lease_id,
        slice_id="job-1",
        worker_id="worker-w1",
        exit_code=0,
        duration_seconds=1.0,
    )
    rep1_ok = await coord.report_slice_outcome(report1)
    assert rep1_ok is True

    # Controller marks job1 COMPLETED and automatically enqueues job2 into coordinator
    j1_status = await controller.get_job("job-1")
    assert j1_status.outcome == TerminalOutcome.COMPLETED

    pending_after_j1 = coord.pending_count
    assert pending_after_j1 == 1

    # Worker leases job2
    lease2 = await coord.lease_slice("worker-w2")
    assert lease2 is not None
    assert lease2.task.slice_id == "job-2"

    report2 = SliceReportPayload(
        lease_id=lease2.lease_id,
        slice_id="job-2",
        worker_id="worker-w2",
        exit_code=0,
        duration_seconds=1.2,
    )
    rep2_ok = await coord.report_slice_outcome(report2)
    assert rep2_ok is True

    # Entire run is now COMPLETED
    run_status = await controller.get_run_status("run-pipeline")
    assert run_status.state == RunState.DONE
    assert run_status.outcome == RunOutcome.SUCCEEDED
    assert run_status.completed_jobs == 2
    assert run_status.failed_jobs == 0


@pytest.mark.anyio
async def test_local_controller_persists_and_hydrates_from_storage() -> None:
    """Verify controller writes runs, jobs, and nodes to storage and hydrates after restart."""
    storage = InMemorySchedulerStorageAdapter()
    q1 = InMemoryJobQueueAdapter()
    ctrl1 = LocalSchedulerControllerAdapter(queue=q1, storage=storage)

    node = ComputeNodeProfile(node_id="node-persist-1")
    await ctrl1.register_node(node)

    run_spec = RunSpec(id="run-persist-1", name="persist-run")
    job_spec = JobSpec(
        id="job-persist-1",
        run_id="run-persist-1",
        name="persist-job",
        command="echo ok",
    )
    submission = RunSubmission(run_spec=run_spec, jobs=[job_spec])
    initial_status = await ctrl1.submit_run(submission)
    assert initial_status.run_id == "run-persist-1"

    await ctrl1.mark_job_running("job-persist-1", "node-persist-1")
    await ctrl1.update_job_outcome("job-persist-1", TerminalOutcome.COMPLETED)

    # Simulate controller restart with a fresh LocalSchedulerControllerAdapter backed by same storage
    q2 = InMemoryJobQueueAdapter()
    ctrl2 = LocalSchedulerControllerAdapter(queue=q2, storage=storage)

    hydrated_jobs = await ctrl2.list_jobs()
    assert len(hydrated_jobs) == 1
    assert hydrated_jobs[0].id == "job-persist-1"
    assert hydrated_jobs[0].outcome == TerminalOutcome.COMPLETED

    hydrated_status = await ctrl2.get_run_status("run-persist-1")
    assert hydrated_status.state == RunState.DONE
    assert hydrated_status.completed_jobs == 1

    hydrated_nodes = await ctrl2.list_nodes()
    assert len(hydrated_nodes) == 1
    assert hydrated_nodes[0].node_id == "node-persist-1"

    hydrated_runs = await ctrl2.list_runs()
    assert len(hydrated_runs) == 1
    assert hydrated_runs[0].run_id == "run-persist-1"


@pytest.mark.anyio
async def test_hydrate_reconciles_stranded_pending_and_running_jobs_to_cancelled() -> (
    None
):
    """Verify controller restart hydration reconciles orphaned non-terminal jobs/runs to CANCELLED."""
    storage = InMemorySchedulerStorageAdapter()
    q1 = InMemoryJobQueueAdapter()
    ctrl1 = LocalSchedulerControllerAdapter(queue=q1, storage=storage)

    pending_sub = RunSubmission(
        run_spec=RunSpec(id="run-orphan-pending", name="orphan-pending"),
        jobs=[
            JobSpec(
                id="job-orphan-pending",
                run_id="run-orphan-pending",
                name="orphan-p",
                command="echo pending",
            )
        ],
    )
    running_sub = RunSubmission(
        run_spec=RunSpec(id="run-orphan-running", name="orphan-running"),
        jobs=[
            JobSpec(
                id="job-orphan-running",
                run_id="run-orphan-running",
                name="orphan-r",
                command="echo running",
            )
        ],
    )
    done_sub = RunSubmission(
        run_spec=RunSpec(id="run-done-keep", name="done-keep"),
        jobs=[
            JobSpec(
                id="job-done-keep",
                run_id="run-done-keep",
                name="done-k",
                command="echo done",
            )
        ],
    )
    await ctrl1.submit_run(pending_sub)
    await ctrl1.submit_run(running_sub)
    await ctrl1.mark_job_running("job-orphan-running", "worker-gone")
    await ctrl1.submit_run(done_sub)
    await ctrl1.update_job_outcome("job-done-keep", TerminalOutcome.COMPLETED)

    # Restart controller with fresh empty coordinator backed by same storage
    q2 = InMemoryJobQueueAdapter()
    coord2 = SliceLeaseCoordinator()
    ctrl2 = LocalSchedulerControllerAdapter(
        queue=q2, lease_coordinator=coord2, storage=storage
    )
    await ctrl2.hydrate_from_storage()

    job_p = await ctrl2.get_job("job-orphan-pending")
    job_r = await ctrl2.get_job("job-orphan-running")
    job_d = await ctrl2.get_job("job-done-keep")
    assert job_p.state == JobState.DONE
    assert job_p.outcome == TerminalOutcome.CANCELLED
    assert job_r.state == JobState.DONE
    assert job_r.outcome == TerminalOutcome.CANCELLED
    assert job_d.outcome == TerminalOutcome.COMPLETED

    # Verify reconciled states were persisted back to durable storage
    persisted_runs = {r.run_id: r for r in await storage.list_runs()}
    pending_report = persisted_runs["run-orphan-pending"]
    running_report = persisted_runs["run-orphan-running"]
    done_report = persisted_runs["run-done-keep"]
    pending_outcome = pending_report.outcome
    running_outcome = running_report.outcome
    done_outcome = done_report.outcome
    assert pending_report.state == RunState.DONE
    assert pending_outcome == RunOutcome.CANCELLED
    assert running_report.state == RunState.DONE
    assert running_outcome == RunOutcome.CANCELLED
    assert done_outcome == RunOutcome.SUCCEEDED


@pytest.mark.anyio
async def test_cancel_group_cancels_only_target_subtree_and_evicts_leases() -> None:
    """Verify subtree cancel leaves sibling groups running and evicts only target leases."""
    queue = InMemoryJobQueueAdapter()
    coord = SliceLeaseCoordinator()
    ctrl = LocalSchedulerControllerAdapter(queue=queue, lease_coordinator=coord)

    sub = RunSubmission(
        run_spec=RunSpec(id="run-grp-1", name="grouped-run"),
        jobs=[
            JobSpec(
                id="job-a1",
                run_id="run-grp-1",
                name="a1",
                command="sleep 10",
                group_path=("packages", "core", "unit"),
            ),
            JobSpec(
                id="job-a2",
                run_id="run-grp-1",
                name="a2",
                command="sleep 10",
                group_path=("packages", "core", "fuzz"),
            ),
            JobSpec(
                id="job-b1",
                run_id="run-grp-1",
                name="b1",
                command="sleep 10",
                group_path=("packages", "cli", "unit"),
            ),
        ],
    )
    await ctrl.submit_run(sub)
    leases = [
        await coord.lease_slice("worker-1"),
        await coord.lease_slice("worker-2"),
        await coord.lease_slice("worker-3"),
    ]
    leases_by_job = {
        lse.task.slice_id: lse.lease_id for lse in leases if lse is not None
    }
    assert set(leases_by_job) == {"job-a1", "job-a2", "job-b1"}

    report = await ctrl.cancel_group("run-grp-1", ("packages", "core"))
    rep_state = report.state
    assert rep_state == RunState.RUNNING

    job_a1 = await ctrl.get_job("job-a1")
    job_a2 = await ctrl.get_job("job-a2")
    job_b1 = await ctrl.get_job("job-b1")
    assert job_a1.outcome == TerminalOutcome.CANCELLED
    assert job_a2.outcome == TerminalOutcome.CANCELLED
    assert job_b1.outcome is None
    assert job_b1.state != JobState.DONE

    evicted = coord.get_cancelled_lease_ids(list(leases_by_job.values()))
    assert leases_by_job["job-a1"] in evicted
    assert leases_by_job["job-a2"] in evicted
    assert leases_by_job["job-b1"] not in evicted

    # Cancelling remaining sibling group completes the run
    final_report = await ctrl.cancel_group("run-grp-1", ("packages", "cli"))
    final_state = final_report.state
    final_outcome = final_report.outcome
    assert final_state == RunState.DONE
    assert final_outcome == RunOutcome.CANCELLED


@pytest.mark.anyio
async def test_cancel_job_cascade_cancels_transitive_dependents() -> None:
    """Verify cancel_job cascades to DAG dependents only when cascade=True."""
    queue = InMemoryJobQueueAdapter()
    coord = SliceLeaseCoordinator()
    ctrl = LocalSchedulerControllerAdapter(queue=queue, lease_coordinator=coord)

    await ctrl.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="run-cas-off", name="cascade-off"),
            jobs=[
                JobSpec(id="a1", run_id="run-cas-off", name="a1", command="echo 1"),
                JobSpec(id="b1", run_id="run-cas-off", name="b1", command="echo 2"),
                JobSpec(id="c1", run_id="run-cas-off", name="c1", command="echo 3"),
            ],
            dependencies={"c1": ["b1"], "b1": ["a1"]},
        )
    )
    cancelled_single = await ctrl.cancel_job("a1", cascade=False)
    assert cancelled_single.outcome == TerminalOutcome.CANCELLED
    child_non_cascade = await ctrl.get_job("b1")
    assert child_non_cascade.outcome is None

    coord2 = SliceLeaseCoordinator()
    ctrl2 = LocalSchedulerControllerAdapter(
        queue=InMemoryJobQueueAdapter(), lease_coordinator=coord2
    )
    await ctrl2.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="run-cas-on", name="cascade-on"),
            jobs=[
                JobSpec(id="a2", run_id="run-cas-on", name="a2", command="echo 1"),
                JobSpec(id="b2", run_id="run-cas-on", name="b2", command="echo 2"),
                JobSpec(id="c2", run_id="run-cas-on", name="c2", command="echo 3"),
                JobSpec(id="d2", run_id="run-cas-on", name="d2", command="echo 4"),
            ],
            dependencies={"c2": ["b2"], "b2": ["a2"]},
        )
    )
    leases2 = [await coord2.lease_slice("w1"), await coord2.lease_slice("w2")]
    leases_by_job2 = {
        lse.task.slice_id: lse.lease_id for lse in leases2 if lse is not None
    }
    assert set(leases_by_job2) == {"a2", "d2"}

    cancelled_root = await ctrl2.cancel_job("a2", cascade=True)
    assert cancelled_root.outcome == TerminalOutcome.CANCELLED
    b2 = await ctrl2.get_job("b2")
    c2 = await ctrl2.get_job("c2")
    d2 = await ctrl2.get_job("d2")
    assert b2.outcome == TerminalOutcome.CANCELLED
    assert c2.outcome == TerminalOutcome.CANCELLED
    assert d2.outcome is None
    evicted2 = coord2.get_cancelled_lease_ids(
        [leases_by_job2["a2"], leases_by_job2["d2"]]
    )
    assert evicted2 == [leases_by_job2["a2"]]


@pytest.mark.asyncio
async def test_mark_job_running_computes_deadline_at_from_timeout_seconds() -> None:
    """Verify mark_job_running populates deadline_at when timeout_seconds is set."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id="run-dl", name="deadline-test"),
            jobs=[
                JobSpec(
                    id="job-dl-1",
                    run_id="run-dl",
                    name="timed-job",
                    command="echo ok",
                    timeout_seconds=120,
                )
            ],
        )
    )
    before = await controller.get_job("job-dl-1")
    assert before.deadline_at is None
    assert before.running_at is None
    assert before.completed_at is None

    await controller.mark_job_running("job-dl-1", "worker-1")
    after = await controller.get_job("job-dl-1")
    assert after.state == JobState.RUNNING
    assert after.deadline_at is not None
    assert after.running_at is not None
    assert after.completed_at is None
    delta = (after.deadline_at - after.updated_at).total_seconds()
    assert 119.0 <= delta <= 121.0

    await controller.update_job_outcome("job-dl-1", TerminalOutcome.COMPLETED)
    done = await controller.get_job("job-dl-1")
    assert done.running_at == after.running_at
    assert done.running_at is not None
    assert done.completed_at is not None
    assert done.completed_at >= done.running_at


@pytest.mark.asyncio
async def test_submit_run_appends_jobs_to_shared_github_action_run() -> None:
    """Verify multiple matrix submissions sharing github-action-<run_id> merge into one run."""
    queue = InMemoryJobQueueAdapter()
    controller = LocalSchedulerControllerAdapter(queue=queue)
    run_id = "github-action-123456"

    report1 = await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id=run_id, name=f"CI Run [{run_id}]"),
            jobs=[
                JobSpec(
                    id="job-pkg-a-0",
                    run_id=run_id,
                    name="mutation-pkg_a-batch-0",
                    command="echo a",
                    group_path=("packages", "pkg_a"),
                )
            ],
        )
    )
    assert report1.total_jobs == 1

    report2 = await controller.submit_run(
        RunSubmission(
            run_spec=RunSpec(id=run_id, name=f"CI Run [{run_id}]"),
            jobs=[
                JobSpec(
                    id="job-pkg-b-0",
                    run_id=run_id,
                    name="mutation-pkg_b-batch-0",
                    command="echo b",
                    group_path=("packages", "pkg_b"),
                )
            ],
        )
    )
    assert report2.total_jobs == 2
    run_jobs = [j for j in await controller.list_jobs() if j.run_id == run_id]
    assert sorted(j.id for j in run_jobs) == ["job-pkg-a-0", "job-pkg-b-0"]


def test_latest_attempt_jobs_deduplicates_retries() -> None:
    """Verify _latest_attempt_jobs collapses failed attempt 1 in favor of attempt 2."""
    from datetime import UTC, datetime, timedelta

    from hexaqueue_core.domain.lifecycle import JobStatus

    t0 = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    failed_v1 = JobSpec(
        id="job-alpha-attempt-1",
        run_id="run-1",
        name="alpha",
        command="echo a",
        group_path=("packages", "core"),
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.FAILED),
        updated_at=t0,
    )
    ok_v2 = JobSpec(
        id="job-alpha-attempt-2",
        run_id="run-1",
        name="alpha",
        command="echo a",
        group_path=("packages", "core"),
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
        updated_at=t0 + timedelta(seconds=30),
    )
    other = JobSpec(
        id="job-beta",
        run_id="run-1",
        name="beta",
        command="echo b",
        group_path=("packages", "core"),
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
        updated_at=t0,
    )

    effective = LocalSchedulerControllerAdapter._latest_attempt_jobs(
        [failed_v1, ok_v2, other]
    )
    assert sorted(j.id for j in effective) == ["job-alpha-attempt-2", "job-beta"]
    assert all(j.outcome == TerminalOutcome.COMPLETED for j in effective)

    # Verify explicit attempt_number wins even without an -attempt-<n> ID suffix
    explicit_v1 = JobSpec(
        id="job-gamma",
        run_id="run-1",
        name="gamma",
        command="echo g",
        group_path=("packages", "core"),
        attempt_number=1,
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.FAILED),
        updated_at=t0 + timedelta(seconds=60),
    )
    explicit_v2 = JobSpec(
        id="job-gamma",
        run_id="run-1",
        name="gamma",
        command="echo g",
        group_path=("packages", "core"),
        attempt_number=2,
        status=JobStatus(state=JobState.DONE, outcome=TerminalOutcome.COMPLETED),
        updated_at=t0,
    )
    effective_explicit = LocalSchedulerControllerAdapter._latest_attempt_jobs(
        [explicit_v1, explicit_v2]
    )
    assert len(effective_explicit) == 1
    assert effective_explicit[0].attempt_number == 2
    assert effective_explicit[0].outcome == TerminalOutcome.COMPLETED


@pytest.mark.asyncio
async def test_local_controller_records_full_multi_hop_lifecycle_events() -> None:
    """Verify LocalSchedulerControllerAdapter records full multi-hop lifecycle_events."""
    storage = InMemorySchedulerStorageAdapter()
    queue = InMemoryJobQueueAdapter()
    ctrl = LocalSchedulerControllerAdapter(queue=queue, storage=storage)

    run_spec = RunSpec(id="run-multihop", name="multihop-run")
    job_spec = JobSpec(
        id="job-multihop-1",
        run_id="run-multihop",
        name="multihop-job",
        command="echo ok",
    )
    await ctrl.submit_run(RunSubmission(run_spec=run_spec, jobs=[job_spec]))
    await ctrl.hold_job("job-multihop-1")
    await ctrl.release_job("job-multihop-1")
    await ctrl.mark_job_running("job-multihop-1", "worker-a")
    await ctrl.mark_job_pending("job-multihop-1", reason="Preempted by priority")
    await ctrl.mark_job_running("job-multihop-1", "worker-b")
    await ctrl.update_job_outcome(
        "job-multihop-1", TerminalOutcome.COMPLETED, reason="Succeeded"
    )

    stored = await ctrl.get_job("job-multihop-1")
    states = [ev.state for ev in stored.lifecycle_events]
    assert states == [
        JobState.PENDING,
        JobState.BLOCKED,
        JobState.PENDING,
        JobState.RUNNING,
        JobState.PENDING,
        JobState.RUNNING,
        JobState.DONE,
    ]
    assert stored.lifecycle_events[-1].outcome == TerminalOutcome.COMPLETED
    assert stored.lifecycle_events[-1].worker_id == "worker-b"


@pytest.mark.asyncio
async def test_local_controller_fail_fast_cancels_remaining_jobs() -> None:
    """Verify fail_fast=True cancels pending, running, and dependent jobs on first failure."""
    storage = InMemorySchedulerStorageAdapter()
    queue = InMemoryJobQueueAdapter()
    lease_coord = MagicMock()
    lease_coord.enqueue_job = AsyncMock()
    lease_coord.cancel_task = AsyncMock()
    terminal_events: list[tuple[str, str]] = []

    async def _on_terminal(run_id: str, outcome: str) -> None:
        terminal_events.append((run_id, outcome))

    ctrl = LocalSchedulerControllerAdapter(
        queue=queue,
        storage=storage,
        lease_coordinator=lease_coord,
    )
    ctrl.set_run_terminal_hook(_on_terminal)

    run_spec = RunSpec(id="run-ff-1", name="fail-fast-run", fail_fast=True)
    j1 = JobSpec(id="ff-j1", run_id="run-ff-1", name="j1", command="echo 1")
    j2 = JobSpec(id="ff-j2", run_id="run-ff-1", name="j2", command="echo 2")
    j3 = JobSpec(id="ff-j3", run_id="run-ff-1", name="j3", command="echo 3")
    j4_dep = JobSpec(id="ff-j4", run_id="run-ff-1", name="j4", command="echo 4")
    await ctrl.submit_run(
        RunSubmission(
            run_spec=run_spec,
            jobs=[j1, j2, j3, j4_dep],
            dependencies={"ff-j4": ["ff-j2"]},
        )
    )

    await ctrl.mark_job_running("ff-j1", "worker-1")
    await ctrl.mark_job_running("ff-j2", "worker-2")
    # j1 fails -> j2 (RUNNING), j3 (PENDING), and j4 (SUBMITTED) must all be cancelled
    await ctrl.update_job_outcome("ff-j1", TerminalOutcome.FAILED, reason="boom")

    status = await ctrl.get_run_status("run-ff-1")
    assert status.fail_fast is True
    assert status.state == RunState.DONE
    assert status.outcome == RunOutcome.PARTIALLY_FAILED

    for jid in ("ff-j2", "ff-j3", "ff-j4"):
        job = await ctrl.get_job(jid)
        assert job.state == JobState.DONE
        assert job.outcome == TerminalOutcome.CANCELLED
        assert "fail-fast" in (job.status.reason or "")

    lease_coord.cancel_task.assert_awaited_once_with("run-ff-1")
    assert terminal_events == [("run-ff-1", RunOutcome.PARTIALLY_FAILED.value)]


@pytest.mark.asyncio
async def test_local_controller_fail_fast_disabled_leaves_other_jobs_active() -> None:
    """Verify fail_fast=False does not cancel unrelated pending/running jobs on failure."""
    storage = InMemorySchedulerStorageAdapter()
    queue = InMemoryJobQueueAdapter()
    ctrl = LocalSchedulerControllerAdapter(queue=queue, storage=storage)

    run_spec = RunSpec(id="run-noff-1", name="normal-run", fail_fast=False)
    j1 = JobSpec(id="noff-j1", run_id="run-noff-1", name="j1", command="echo 1")
    j2 = JobSpec(id="noff-j2", run_id="run-noff-1", name="j2", command="echo 2")
    await ctrl.submit_run(RunSubmission(run_spec=run_spec, jobs=[j1, j2]))

    await ctrl.mark_job_running("noff-j1", "worker-1")
    await ctrl.update_job_outcome("noff-j1", TerminalOutcome.FAILED, reason="boom")

    j2_state = await ctrl.get_job("noff-j2")
    assert j2_state.state == JobState.PENDING
    status = await ctrl.get_run_status("run-noff-1")
    assert status.fail_fast is False
    assert status.state == RunState.RUNNING


@pytest.mark.asyncio
async def test_local_controller_fail_fast_survives_hydration() -> None:
    """Verify fail_fast=True is persisted and restored across controller hydration."""
    storage = InMemorySchedulerStorageAdapter()
    queue1 = InMemoryJobQueueAdapter()
    ctrl1 = LocalSchedulerControllerAdapter(queue=queue1, storage=storage)

    run_spec = RunSpec(id="run-ff-hydrate", name="hydrate-ff", fail_fast=True)
    j1 = JobSpec(id="ffh-j1", run_id="run-ff-hydrate", name="j1", command="echo 1")
    await ctrl1.submit_run(RunSubmission(run_spec=run_spec, jobs=[j1]))

    queue2 = InMemoryJobQueueAdapter()
    ctrl2 = LocalSchedulerControllerAdapter(queue=queue2, storage=storage)
    restored = await ctrl2.get_run_status("run-ff-hydrate")
    assert restored.fail_fast is True


@pytest.mark.asyncio
async def test_local_controller_run_metadata_survives_hydration() -> None:
    """Verify owner, tags, fail_fast, and notifications survive controller hydration."""
    storage = InMemorySchedulerStorageAdapter()
    queue1 = InMemoryJobQueueAdapter()
    ctrl1 = LocalSchedulerControllerAdapter(queue=queue1, storage=storage)

    policy = NotificationPolicy(
        targets=["slack://alerts"],
        triggers=NotificationTrigger.ERRORS,
    )
    run_spec = RunSpec(
        id="run-meta-hydrate",
        name="hydrate-meta",
        owner="rjdw",
        tags=["ci", "team:platform"],
        fail_fast=True,
        notifications=[policy],
    )
    j1 = JobSpec(
        id="meta-j1",
        run_id="run-meta-hydrate",
        name="j1",
        command="echo 1",
        owner="rjdw",
    )
    await ctrl1.submit_run(RunSubmission(run_spec=run_spec, jobs=[j1]))

    queue2 = InMemoryJobQueueAdapter()
    ctrl2 = LocalSchedulerControllerAdapter(queue=queue2, storage=storage)
    restored = await ctrl2.get_run_status("run-meta-hydrate")
    assert restored.owner == "rjdw"
    assert restored.tags == ["ci", "team:platform"]
    assert restored.fail_fast is True
    assert restored.notifications == [policy]

    hydrated_spec = ctrl2._runs["run-meta-hydrate"].run_spec
    assert hydrated_spec.owner == "rjdw"
    assert hydrated_spec.tags == ["ci", "team:platform"]
    assert hydrated_spec.fail_fast is True
    assert hydrated_spec.notifications == [policy]


@pytest.mark.asyncio
async def test_terminal_run_notification_dedup_and_hydration_suppression() -> None:
    """Verify completed runs do not re-notify on repeated checks or restart hydration (#400)."""
    dispatched: list[tuple[str, str]] = []

    class _FakeDispatcher:
        async def async_dispatch_job_event(
            self, job_spec: Any, trigger: Any, details: Any = None
        ) -> None:
            pass

        async def async_dispatch_run_event(
            self, run_spec: Any, trigger: Any, details: Any = None
        ) -> None:
            dispatched.append((run_spec.id, str(trigger)))

    storage = InMemorySchedulerStorageAdapter()
    queue1 = InMemoryJobQueueAdapter()
    dispatcher: Any = _FakeDispatcher()
    ctrl1 = LocalSchedulerControllerAdapter(
        queue=queue1, storage=storage, notification_dispatcher=dispatcher
    )
    run_spec = RunSpec(
        id="run-dedup-400",
        name="dedup-test",
        owner="rjdw",
        notifications=[
            NotificationPolicy(
                targets=["ntfy://test"], triggers=NotificationTrigger.ALL
            )
        ],
    )
    j1 = JobSpec(
        id="dedup-j1",
        run_id="run-dedup-400",
        name="j1",
        command="false",
        owner="rjdw",
    )
    await ctrl1.submit_run(RunSubmission(run_spec=run_spec, jobs=[j1]))
    dispatched.clear()
    await ctrl1.update_job_outcome("dedup-j1", TerminalOutcome.FAILED, reason="boom")
    assert len(dispatched) == 1

    # Repeated terminal check for the same (state, outcome) is suppressed
    await ctrl1._check_and_notify_run_completion(ctrl1._runs["run-dedup-400"])
    assert len(dispatched) == 1

    # Restart hydration of the already-terminal run emits zero new alerts
    queue2 = InMemoryJobQueueAdapter()
    ctrl2 = LocalSchedulerControllerAdapter(
        queue=queue2, storage=storage, notification_dispatcher=dispatcher
    )
    await ctrl2.hydrate_from_storage()
    await ctrl2._check_and_notify_run_completion(ctrl2._runs["run-dedup-400"])
    assert len(dispatched) == 1
