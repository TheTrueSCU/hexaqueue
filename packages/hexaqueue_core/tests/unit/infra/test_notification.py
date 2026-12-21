"""Unit tests for NotificationDispatcher in hexaqueue_core.infra."""

from unittest.mock import MagicMock

import pytest
from hexastack_core.ports.notification import (
    NotificationPort,
    NotificationPriority,
)

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import (
    JobState,
    JobStatus,
    TerminalOutcome,
)
from hexaqueue_core.domain.notification import (
    NotificationPolicy,
    NotificationTrigger,
)
from hexaqueue_core.domain.run import RunSpec
from hexaqueue_core.infra.notification import NotificationDispatcher


def test_dispatcher_disabled_when_port_is_none() -> None:
    """Verify dispatcher acts as a safe no-op when notification_port is None."""
    dispatcher = NotificationDispatcher(notification_port=None)
    res_enabled = dispatcher.is_enabled
    assert res_enabled is False

    job = JobSpec(
        id="job-1",
        run_id="run-1",
        name="test-task",
        command="echo hello",
    )
    res_job = dispatcher.dispatch_job_event(job, NotificationTrigger.FAILED)
    assert res_job == []

    run = RunSpec(id="run-1", name="test-run", jobs=[job])
    res_run = dispatcher.dispatch_run_event(run, NotificationTrigger.COMPLETED)
    assert res_run == []

    res_step = dispatcher.dispatch_step_event(
        "wf-1", "step-1", NotificationTrigger.STARTED
    )
    assert res_step == []


def test_dispatcher_job_event_delivery_and_escalation() -> None:
    """Verify job event policy matching, target registration, and priority escalation."""
    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True

    policy = NotificationPolicy(
        targets=["slack://channel-a"],
        triggers=NotificationTrigger.ERRORS,
        priority=NotificationPriority.NORMAL,
        escalate_on_error=True,
        tags=["ci"],
    )

    job = JobSpec(
        id="job-42",
        run_id="run-99",
        name="compile-bin",
        command="make all",
        notifications=[policy],
        status=JobStatus(
            state=JobState.DONE,
            outcome=TerminalOutcome.FAILED,
            reason="Segmentation fault",
        ),
    )

    dispatcher = NotificationDispatcher(notification_port=mock_port)
    assert dispatcher.is_enabled is True

    # 1. Non-matching trigger: STARTED
    res_started = dispatcher.dispatch_job_event(job, NotificationTrigger.STARTED)
    assert res_started == []
    assert mock_port.notify.call_count == 0

    # 2. Matching trigger: FAILED
    res_failed = dispatcher.dispatch_job_event(
        job,
        NotificationTrigger.FAILED,
        details={"exit_code": 139, "node_id": "worker-node-3"},
    )
    assert res_failed == [True]
    assert mock_port.notify.call_count == 1

    call_args = mock_port.notify.call_args.kwargs
    assert call_args["title"] == "[Hexaqueue] Job compile-bin (job-42): FAILED"
    assert "**Exit Code:** `139`" in call_args["body"]
    assert "**Node:** `worker-node-3`" in call_args["body"]
    assert "Segmentation fault" in call_args["body"]
    assert call_args["priority"] == NotificationPriority.HIGH
    assert call_args["targets"] == ["slack://channel-a"]
    assert "failed" in call_args["tags"]
    assert "ci" in call_args["tags"]


def test_dispatcher_job_event_custom_template() -> None:
    """Verify custom message formatting template interpolation."""
    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True

    policy = NotificationPolicy(
        triggers=NotificationTrigger.COMPLETED,
        template="Job {job.name} finished with trigger {trigger.name}! Node: {node}",
    )
    job = JobSpec(
        id="job-10",
        run_id="run-1",
        name="test-runner",
        command="pytest",
        notifications=[policy],
    )

    dispatcher = NotificationDispatcher(notification_port=mock_port)
    res = dispatcher.dispatch_job_event(
        job,
        NotificationTrigger.COMPLETED,
        details={"node": "gpu-node-1"},
    )
    assert res == [True]

    call_args = mock_port.notify.call_args.kwargs
    assert (
        call_args["body"]
        == "Job test-runner finished with trigger COMPLETED! Node: gpu-node-1"
    )


def test_dispatcher_run_event_delivery() -> None:
    """Verify run-level notification delivery with aggregate job stats."""
    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True

    policy = NotificationPolicy(
        triggers=NotificationTrigger.COMPLETED | NotificationTrigger.FAILED,
        priority=NotificationPriority.NORMAL,
        escalate_on_error=False,
    )
    job = JobSpec(id="job-1", run_id="run-1", name="task-1", command="echo 1")
    run = RunSpec(
        id="run-100",
        name="nightly-pipeline",
        jobs=[job],
        notifications=[policy],
    )

    dispatcher = NotificationDispatcher(notification_port=mock_port)
    res = dispatcher.dispatch_run_event(
        run,
        NotificationTrigger.COMPLETED,
        details={"completed_jobs": 10, "failed_jobs": 0, "duration_seconds": 45.2},
    )
    assert res == [True]

    call_args = mock_port.notify.call_args.kwargs
    assert call_args["title"] == "[Hexaqueue] Run nightly-pipeline (run-100): COMPLETED"
    assert "**Total Jobs:** 1" in call_args["body"]
    assert "**Completed Jobs:** 10" in call_args["body"]
    assert "**Duration:** 45.20s" in call_args["body"]
    assert call_args["priority"] == NotificationPriority.NORMAL


def test_dispatcher_run_event_prefers_context_total_jobs() -> None:
    """Verify run body prefers details['total_jobs'] over len(run.jobs)."""
    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True
    policy = NotificationPolicy(triggers=NotificationTrigger.COMPLETED)
    run = RunSpec(id="run-empty-jobs", name="unified", jobs=[], notifications=[policy])
    dispatcher = NotificationDispatcher(notification_port=mock_port)
    res = dispatcher.dispatch_run_event(
        run,
        NotificationTrigger.COMPLETED,
        details={"total_jobs": 34, "completed_jobs": 34, "failed_jobs": 0},
    )
    assert res == [True]
    assert "**Total Jobs:** 34" in mock_port.notify.call_args.kwargs["body"]


def test_dispatcher_run_event_prefers_context_state_and_outcome() -> None:
    """Verify run body uses details['run_state']/'run_outcome' instead of empty run.jobs."""
    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True
    policy = NotificationPolicy(triggers=NotificationTrigger.FAILED)
    run = RunSpec(id="run-mismatch", name="ci", jobs=[], notifications=[policy])
    dispatcher = NotificationDispatcher(notification_port=mock_port)
    res = dispatcher.dispatch_run_event(
        run,
        NotificationTrigger.FAILED,
        details={
            "total_jobs": 10,
            "completed_jobs": 9,
            "failed_jobs": 1,
            "run_state": "DONE",
            "run_outcome": "FAILED",
        },
    )
    assert res == [True]
    body = mock_port.notify.call_args.kwargs["body"]
    assert "**Trigger:** `FAILED`" in body
    assert "**Current State:** `DONE`" in body
    assert "**Outcome:** `FAILED`" in body
    assert "**Outcome:** `SUCCEEDED`" not in body


def test_dispatcher_step_event_delivery() -> None:
    """Verify step-level notification dispatching within workflows."""
    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True

    policy = NotificationPolicy(
        triggers=NotificationTrigger.FAILED,
        priority=NotificationPriority.HIGH,
    )

    dispatcher = NotificationDispatcher(notification_port=mock_port)
    res = dispatcher.dispatch_step_event(
        workflow_id="wf-preprocess",
        step_name="shard_dataset",
        trigger=NotificationTrigger.FAILED,
        policies=[policy],
        details={"error": "OutOfMemoryError", "duration_seconds": 12.3},
    )
    assert res == [True]

    call_args = mock_port.notify.call_args.kwargs
    assert (
        call_args["title"]
        == "[Hexaqueue] Workflow wf-preprocess Step shard_dataset: FAILED"
    )
    assert "**Error:** OutOfMemoryError" in call_args["body"]
    assert "**Duration:** 12.30s" in call_args["body"]


@pytest.mark.asyncio
async def test_dispatcher_async_offloading() -> None:
    """Verify async dispatching methods successfully offload to worker threads."""
    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True

    policy = NotificationPolicy(triggers=NotificationTrigger.ALL)
    job = JobSpec(
        id="j-1", run_id="r-1", name="j1", command="ls", notifications=[policy]
    )
    run = RunSpec(id="r-1", name="r1", jobs=[job], notifications=[policy])

    dispatcher = NotificationDispatcher(notification_port=mock_port)

    # Async job event
    res_job = await dispatcher.async_dispatch_job_event(
        job, NotificationTrigger.STARTED
    )
    assert res_job == [True]

    # Async run event
    res_run = await dispatcher.async_dispatch_run_event(
        run, NotificationTrigger.SUBMITTED
    )
    assert res_run == [True]

    # Async step event
    res_step = await dispatcher.async_dispatch_step_event(
        "wf-1", "step-1", NotificationTrigger.COMPLETED, [policy]
    )
    assert res_step == [True]

    # Async with no port
    no_port_disp = NotificationDispatcher(notification_port=None)
    res_none = await no_port_disp.async_dispatch_job_event(
        job, NotificationTrigger.STARTED
    )
    assert res_none == []


def test_notification_routing_config_env_masking_and_ops_dedup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify NotificationRoutingConfig.from_env, secret masking, and ops cooldown dedup."""
    from hexaqueue_core.domain.notification import (
        NotificationAlertCategory,
        NotificationRoutingConfig,
    )

    monkeypatch.setenv("HEXAQUEUE_NOTIFY_OPS_URLS", "ntfy://secret_tok@ntfy.sh/ops")
    monkeypatch.setenv(
        "HEXAQUEUE_NOTIFY_BUDGET_URLS",
        "https://hooks.slack.com/services/T00/B00/SECRET",
    )
    monkeypatch.setenv("HEXAQUEUE_DEFAULT_RUN_NOTIFY_URLS", "discord://id/secret_token")
    monkeypatch.setenv("HEXAQUEUE_NOTIFY_COOLDOWN_SECONDS", "120")

    cfg = NotificationRoutingConfig.from_env()
    assert cfg.ops_critical == ["ntfy://secret_tok@ntfy.sh/ops"]
    assert cfg.budget == ["https://hooks.slack.com/services/T00/B00/SECRET"]
    assert cfg.runs_default == ["discord://id/secret_token"]
    assert cfg.cooldown_seconds == 120.0

    masked = cfg.masked()
    assert "secret_tok" not in masked.ops_critical[0]
    assert "SECRET" not in masked.budget[0]
    assert "secret_token" not in masked.runs_default[0]

    mock_port = MagicMock(spec=NotificationPort)
    mock_port.notify.return_value = True
    now = [10.0]
    dispatcher = NotificationDispatcher(
        notification_port=mock_port,
        routing=cfg,
        clock=lambda: now[0],
    )
    # First alert delivers
    assert (
        dispatcher.dispatch_ops_alert(
            NotificationAlertCategory.OPS_CRITICAL,
            "circuit:pool-a1",
            "Circuit OPEN",
            "Host capacity exhausted",
        )
        is True
    )
    assert mock_port.notify.call_count == 1
    # Duplicate within cooldown is suppressed
    now[0] = 50.0
    assert (
        dispatcher.dispatch_ops_alert(
            NotificationAlertCategory.OPS_CRITICAL,
            "circuit:pool-a1",
            "Circuit OPEN",
            "Host capacity exhausted",
        )
        is False
    )
    assert mock_port.notify.call_count == 1
    # Different category or expired cooldown delivers
    now[0] = 150.0
    assert (
        dispatcher.dispatch_ops_alert(
            NotificationAlertCategory.BUDGET,
            "budget:pool-a1",
            "Budget Throttle",
            "Cap reached",
        )
        is True
    )
    assert mock_port.notify.call_count == 2

    # Adapter exception resilience
    mock_port.notify.side_effect = RuntimeError("Apprise transport error")
    now[0] = 300.0
    assert (
        dispatcher.dispatch_ops_alert(
            NotificationAlertCategory.OPS_CRITICAL,
            "circuit:pool-a1",
            "Circuit OPEN",
            "Still down",
        )
        is False
    )


def test_per_target_circuit_breaker_backoff_half_open_and_isolation() -> None:
    """Verify per-target circuit breaker backoff (5m -> 15m -> 60m), HALF_OPEN probe, and isolation."""
    from hexaqueue_core.domain.notification import (
        NotificationAlertCategory,
        NotificationOwnershipScope,
        NotificationRoutingConfig,
        UserNotificationPreferences,
    )

    mock_port = MagicMock(spec=NotificationPort)
    # Fail only on ntfy-info target (simulating 429), succeed on slack & critical
    fail_targets = {"ntfy://ntfy.sh/hexaqueue-info-test"}

    def _notify_side_effect(**kwargs: object) -> bool:
        targets = kwargs.get("targets")
        if not isinstance(targets, list):
            return True
        return not any(t in fail_targets for t in targets)

    mock_port.notify.side_effect = _notify_side_effect
    now = [1000.0]
    routing = NotificationRoutingConfig(
        ops_info=["ntfy://ntfy.sh/hexaqueue-info-test", "slack://info-chan"],
        ops_critical=["ntfy://ntfy.sh/hexaqueue-crit-test"],
        cooldown_seconds=0.0,
    )
    dispatcher = NotificationDispatcher(
        notification_port=mock_port,
        routing=routing,
        clock=lambda: now[0],
        circuit_base_cooldown=300.0,
        circuit_max_cooldown=3600.0,
    )

    # First ops_info delivery: ntfy fails (opens ntfy circuit for 300s), slack succeeds!
    res1 = dispatcher.dispatch_ops_alert(
        NotificationAlertCategory.OPS_INFO, "k1", "Info", "Body"
    )
    assert res1 is True
    assert mock_port.notify.call_count == 2

    # Second ops_info within 300s: ntfy is skipped (OPEN), slack still delivers!
    now[0] = 1100.0
    res2 = dispatcher.dispatch_ops_alert(
        NotificationAlertCategory.OPS_INFO, "k2", "Info 2", "Body"
    )
    assert res2 is True
    assert mock_port.notify.call_count == 3

    # Critical alert on separate topic is completely isolated and succeeds
    res_crit = dispatcher.dispatch_ops_alert(
        NotificationAlertCategory.OPS_CRITICAL, "c1", "Crit", "Body"
    )
    assert res_crit is True
    assert mock_port.notify.call_count == 4

    # At t=1300s (300s elapsed), HALF_OPEN single probe runs for ntfy; still failing -> 900s (15m)
    now[0] = 1300.0
    dispatcher.dispatch_ops_alert(
        NotificationAlertCategory.OPS_INFO, "k3", "Info 3", "Body"
    )
    assert mock_port.notify.call_count == 6  # both ntfy probe + slack

    # At t=1600s (only 300s after 2nd failure), ntfy is still OPEN (needs 900s)
    now[0] = 1600.0
    dispatcher.dispatch_ops_alert(
        NotificationAlertCategory.OPS_INFO, "k4", "Info 4", "Body"
    )
    assert mock_port.notify.call_count == 7  # only slack

    # Quota resets! At t=2200s (900s elapsed), HALF_OPEN probe succeeds and closes circuit
    fail_targets.clear()
    now[0] = 2200.0
    dispatcher.dispatch_ops_alert(
        NotificationAlertCategory.OPS_INFO, "k5", "Info 5", "Body"
    )
    assert mock_port.notify.call_count == 9  # ntfy probe succeeded + slack
    states = dispatcher.circuit_states()
    ntfy_state = next(v for k, v in states.items() if "ntfy.sh" in k)
    assert ntfy_state["state"] == "closed"

    # Verify ops_info_enabled=False suppresses OPS_INFO completely
    dispatcher.update_routing(
        NotificationRoutingConfig(
            ops_info=["slack://info-chan"],
            ops_info_enabled=False,
            runs_default=["slack://runs"],
            run_triggers=NotificationTrigger.ERRORS,
            job_triggers=NotificationTrigger.NONE,
        )
    )
    suppressed_info = dispatcher.dispatch_ops_alert(
        NotificationAlertCategory.OPS_INFO, "k6", "Info 6", "Body"
    )
    assert suppressed_info is False

    # Verify per-user preferences filtering in dispatcher
    dispatcher.set_user_preferences(
        UserNotificationPreferences(
            user_id="alice",
            targets=["slack://alice-dm"],
            run_triggers=NotificationTrigger.TERMINAL,
            job_triggers=NotificationTrigger.FAILED | NotificationTrigger.PREEMPTED,
            ownership_scope=NotificationOwnershipScope.MINE,
        )
    )
    job = JobSpec(id="j-1", run_id="r-1", name="task", command="echo", owner="alice")
    run = RunSpec(id="r-1", name="run", jobs=[job], owner="alice")
    # Job COMPLETED is suppressed, Job PREEMPTED delivers to alice
    res_job_ok = dispatcher.dispatch_job_event(job, NotificationTrigger.COMPLETED)
    assert res_job_ok == []
    res_job_preempt = dispatcher.dispatch_job_event(job, NotificationTrigger.PREEMPTED)
    assert res_job_preempt == [True]
    # Run failed delivers to both default runs_default and alice's DM
    res_run = dispatcher.dispatch_run_event(run, NotificationTrigger.FAILED)
    assert res_run == [True, True]
