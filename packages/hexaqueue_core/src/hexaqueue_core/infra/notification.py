"""Notification dispatching and alerting router for cluster lifecycle events.

Notes/Architectural Intent:
    Orchestrates notification delivery across jobs, runs, and workflow steps
    by matching lifecycle triggers against configured NotificationPolicy instances.
    Integrates Hexastack NotificationPort, handles dynamic target URL registration,
    formats markdown diagnostics, and provides non-blocking async dispatching via
    worker thread offloading to keep scheduler event loops responsive.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any

from hexastack_core.ports.logging import LoggingPort
from hexastack_core.ports.notification import (
    NotificationPort,
    NotificationPriority,
)

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationPolicy,
    NotificationRoutingConfig,
    NotificationTrigger,
)
from hexaqueue_core.domain.run import RunSpec


class NotificationDispatcher:
    """Dispatches notifications based on NotificationPolicy rules and lifecycle events.

    Notes/Architectural Intent:
        Decouples lifecycle state machines from physical notification delivery.
        Gracefully handles scenarios where notifications are disabled (port is None).
    """

    def __init__(
        self,
        notification_port: NotificationPort | None = None,
        default_policies: list[NotificationPolicy] | None = None,
        routing: NotificationRoutingConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
        logger: LoggingPort | None = None,
    ) -> None:
        """Initialize notification dispatcher.

        Args:
            notification_port: Underlying Hexastack NotificationPort adapter
                (e.g. AppriseNotificationAdapter, StdoutNotificationAdapter).
            default_policies: Global fallback policies applied if entities define none.
            routing: Category-routed Apprise configuration and deduplication cooldown.
            clock: Monotonic clock callable for operational alert deduplication.
            logger: Optional DI LoggingPort for delivery diagnostics.
        """
        self._port = notification_port
        self._default_policies = list(default_policies or [])
        self._routing = routing or NotificationRoutingConfig()
        self._clock = clock
        self._logger = logger
        self._dedup_lock = threading.Lock()
        self._last_ops_alerts: dict[tuple[NotificationAlertCategory, str], float] = {}

    @property
    def is_enabled(self) -> bool:
        """Check whether notifications are actively configured."""
        return self._port is not None

    @property
    def notification_port(self) -> NotificationPort | None:
        """Return the underlying NotificationPort instance, if configured."""
        return self._port

    @property
    def routing(self) -> NotificationRoutingConfig:
        """Return the active category-routed NotificationRoutingConfig."""
        return self._routing

    def update_routing(self, routing: NotificationRoutingConfig) -> None:
        """Update active routing configuration and default run fallback policy at runtime."""
        self._routing = routing
        if routing.runs_default:
            self._default_policies = [
                NotificationPolicy(
                    targets=list(routing.runs_default),
                    triggers=NotificationTrigger.TERMINAL,
                )
            ]
        else:
            self._default_policies = []

    def dispatch_ops_alert(
        self,
        category: NotificationAlertCategory,
        dedup_key: str,
        title: str,
        body: str,
        *,
        priority: NotificationPriority = NotificationPriority.HIGH,
        tags: list[str] | None = None,
    ) -> bool:
        """Dispatch a category-routed, cooldown-deduplicated operational alert.

        Args:
            category: Alert category enum (``OPS_CRITICAL``, ``OPS_INFO``, ``BUDGET``).
            dedup_key: Deduplication key scoped within ``category``.
            title: Alert headline.
            body: Alert diagnostic content.
            priority: Semantic urgency level.
            tags: Optional provider tags.

        Returns:
            True if delivered to at least one target, False if suppressed, unconfigured, or failed.
        """
        if self._port is None:
            return False
        targets = self._routing.targets_for_category(category)
        if not targets:
            return False

        cooldown = self._routing.cooldown_seconds
        if cooldown > 0.0:
            now = self._clock()
            key = (category, dedup_key)
            with self._dedup_lock:
                last_ts = self._last_ops_alerts.get(key)
                if last_ts is not None and (now - last_ts) < cooldown:
                    return False
                self._last_ops_alerts[key] = now

        try:
            return bool(
                self._port.notify(
                    title=title,
                    body=body,
                    priority=priority,
                    tags=list(tags or [category.value, "hexaqueue"]),
                    targets=targets,
                )
            )
        except Exception as exc:  # noqa: BLE001
            if self._logger is not None:
                self._logger.debug(
                    f"Operational alert delivery failed ({category}): {exc}"
                )
            return False

    async def async_dispatch_ops_alert(
        self,
        category: NotificationAlertCategory,
        dedup_key: str,
        title: str,
        body: str,
        *,
        priority: NotificationPriority = NotificationPriority.HIGH,
        tags: list[str] | None = None,
    ) -> bool:
        """Non-blocking async wrapper for ``dispatch_ops_alert``."""
        return await asyncio.to_thread(
            self.dispatch_ops_alert,
            category,
            dedup_key,
            title,
            body,
            priority=priority,
            tags=tags,
        )

    def dispatch_job_event(
        self,
        job: JobSpec,
        trigger: NotificationTrigger,
        details: dict[str, Any] | None = None,
    ) -> list[bool]:
        """Synchronously evaluate policies and dispatch alerts for a job lifecycle event.

        Args:
            job: The affected JobSpec.
            trigger: Fired lifecycle trigger.
            details: Optional contextual metadata (exit code, node ID, preemption reason).

        Returns:
            List of boolean results indicating delivery status for each matched policy.
        """
        if not self._port:
            return []

        policies = job.notifications or self._default_policies
        results: list[bool] = []
        context = dict(details or {})

        for policy in policies:
            if not policy.triggers.matches(trigger):
                continue

            title = f"[Hexaqueue] Job {job.name} ({job.id}): {trigger.name}"
            body = self._format_job_body(job, trigger, context, policy.template)
            priority = self._calculate_priority(policy, trigger)
            tags = list(policy.tags) + [trigger.name.lower(), "job", "hexaqueue"]

            delivered = self._deliver_notification(
                title=title,
                body=body,
                priority=priority,
                tags=tags,
                targets=policy.targets,
            )
            results.append(delivered)

        return results

    def dispatch_run_event(
        self,
        run: RunSpec,
        trigger: NotificationTrigger,
        details: dict[str, Any] | None = None,
    ) -> list[bool]:
        """Synchronously evaluate policies and dispatch alerts for an aggregated run event.

        Args:
            run: The affected RunSpec.
            trigger: Fired lifecycle trigger.
            details: Optional contextual metadata (total jobs, duration, failed count).

        Returns:
            List of boolean results indicating delivery status for each matched policy.
        """
        if not self._port:
            return []

        policies = run.notifications or self._default_policies
        results: list[bool] = []
        context = dict(details or {})

        for policy in policies:
            if not policy.triggers.matches(trigger):
                continue

            title = f"[Hexaqueue] Run {run.name} ({run.id}): {trigger.name}"
            body = self._format_run_body(run, trigger, context, policy.template)
            priority = self._calculate_priority(policy, trigger)
            tags = list(policy.tags) + [trigger.name.lower(), "run", "hexaqueue"]

            delivered = self._deliver_notification(
                title=title,
                body=body,
                priority=priority,
                tags=tags,
                targets=policy.targets,
            )
            results.append(delivered)

        return results

    def dispatch_step_event(
        self,
        workflow_id: str,
        step_name: str,
        trigger: NotificationTrigger,
        policies: list[NotificationPolicy] | None = None,
        details: dict[str, Any] | None = None,
    ) -> list[bool]:
        """Synchronously evaluate policies and dispatch alerts for a workflow step event.

        Args:
            workflow_id: Parent workflow or DAG execution ID.
            step_name: Specific workflow step identifier.
            trigger: Fired lifecycle trigger.
            policies: Explicit step-level notification policies.
            details: Optional contextual metadata.

        Returns:
            List of boolean results indicating delivery status for each matched policy.
        """
        if not self._port:
            return []

        active_policies = policies or self._default_policies
        results: list[bool] = []
        context = dict(details or {})

        for policy in active_policies:
            if not policy.triggers.matches(trigger):
                continue

            title = (
                f"[Hexaqueue] Workflow {workflow_id} Step {step_name}: {trigger.name}"
            )
            body = self._format_step_body(
                workflow_id, step_name, trigger, context, policy.template
            )
            priority = self._calculate_priority(policy, trigger)
            tags = list(policy.tags) + [
                trigger.name.lower(),
                "workflow",
                "step",
                "hexaqueue",
            ]

            delivered = self._deliver_notification(
                title=title,
                body=body,
                priority=priority,
                tags=tags,
                targets=policy.targets,
            )
            results.append(delivered)

        return results

    async def async_dispatch_job_event(
        self,
        job: JobSpec,
        trigger: NotificationTrigger,
        details: dict[str, Any] | None = None,
    ) -> list[bool]:
        """Asynchronously dispatch job notifications offloaded to a worker thread.

        Args:
            job: The affected JobSpec.
            trigger: Fired lifecycle trigger.
            details: Optional contextual metadata.

        Returns:
            List of boolean delivery results.
        """
        if not self._port:
            return []
        return await asyncio.to_thread(self.dispatch_job_event, job, trigger, details)

    async def async_dispatch_run_event(
        self,
        run: RunSpec,
        trigger: NotificationTrigger,
        details: dict[str, Any] | None = None,
    ) -> list[bool]:
        """Asynchronously dispatch run notifications offloaded to a worker thread.

        Args:
            run: The affected RunSpec.
            trigger: Fired lifecycle trigger.
            details: Optional contextual metadata.

        Returns:
            List of boolean delivery results.
        """
        if not self._port:
            return []
        return await asyncio.to_thread(self.dispatch_run_event, run, trigger, details)

    async def async_dispatch_step_event(
        self,
        workflow_id: str,
        step_name: str,
        trigger: NotificationTrigger,
        policies: list[NotificationPolicy] | None = None,
        details: dict[str, Any] | None = None,
    ) -> list[bool]:
        """Asynchronously dispatch step notifications offloaded to a worker thread.

        Args:
            workflow_id: Parent workflow ID.
            step_name: Workflow step name.
            trigger: Fired lifecycle trigger.
            policies: Step policies.
            details: Contextual metadata.

        Returns:
            List of boolean delivery results.
        """
        if not self._port:
            return []
        return await asyncio.to_thread(
            self.dispatch_step_event, workflow_id, step_name, trigger, policies, details
        )

    def _deliver_notification(
        self,
        title: str,
        body: str,
        priority: NotificationPriority,
        tags: list[str],
        targets: list[str],
    ) -> bool:
        """Deliver notification payload to underlying NotificationPort.

        Args:
            title: Headline or alert summary.
            body: Markdown or plaintext diagnostic body.
            priority: Notification urgency level.
            tags: Categorical tags for matching providers.
            targets: Destination URLs for ad-hoc routing.

        Returns:
            True if delivered successfully, False otherwise.

        Notes/Architectural Intent:
            Passes ad-hoc destination targets directly to `NotificationPort.notify(..., targets=...)`
            without mutating adapter singleton state.
        """
        if self._port is None:
            return False

        return bool(
            self._port.notify(
                title=title,
                body=body,
                priority=priority,
                tags=tags,
                targets=targets or None,
            )
        )

    def _calculate_priority(
        self,
        policy: NotificationPolicy,
        trigger: NotificationTrigger,
    ) -> NotificationPriority:
        """Determine effective priority with optional error escalation."""
        if policy.escalate_on_error and trigger in NotificationTrigger.ERRORS:
            if trigger in (NotificationTrigger.FAILED, NotificationTrigger.TIMED_OUT):
                return NotificationPriority.HIGH
            return NotificationPriority.HIGH
        return policy.priority

    def _format_job_body(
        self,
        job: JobSpec,
        trigger: NotificationTrigger,
        context: dict[str, Any],
        template: str | None,
    ) -> str:
        """Format markdown body for a job notification."""
        if template:
            return template.format(job=job, trigger=trigger, **context)

        lines = [
            f"**Job:** `{job.name}` (`{job.id}`)",
            f"**Run ID:** `{job.run_id}`",
            f"**Trigger:** `{trigger.name}`",
            f"**Current State:** `{job.state.value}`",
        ]
        if job.outcome:
            lines.append(f"**Outcome:** `{job.outcome.value}`")
        if "exit_code" in context:
            lines.append(f"**Exit Code:** `{context['exit_code']}`")
        if "node_id" in context:
            lines.append(f"**Node:** `{context['node_id']}`")
        if "reason" in context and context["reason"]:
            lines.append(f"**Reason:** {context['reason']}")
        elif job.status.reason:
            lines.append(f"**Reason:** {job.status.reason}")

        lines.extend(
            [
                f"**Command:** `{job.command}`",
                f"**CPUs / RAM:** {job.resources.cpus} cores / {job.resources.ram_mb} MB",
            ]
        )
        return "\n".join(lines)

    def _format_run_body(
        self,
        run: RunSpec,
        trigger: NotificationTrigger,
        context: dict[str, Any],
        template: str | None,
    ) -> str:
        """Format markdown body for an aggregated run notification."""
        if template:
            return template.format(run=run, trigger=trigger, **context)

        lines = [
            f"**Run:** `{run.name}` (`{run.id}`)",
            f"**Trigger:** `{trigger.name}`",
            f"**Current State:** `{run.state.value}`",
        ]
        if run.outcome:
            lines.append(f"**Outcome:** `{run.outcome.value}`")
        lines.append(f"**Total Jobs:** {len(run.jobs)}")

        if "completed_jobs" in context:
            lines.append(f"**Completed Jobs:** {context['completed_jobs']}")
        if "failed_jobs" in context:
            lines.append(f"**Failed Jobs:** {context['failed_jobs']}")
        if "duration_seconds" in context:
            lines.append(f"**Duration:** {context['duration_seconds']:.2f}s")

        return "\n".join(lines)

    def _format_step_body(
        self,
        workflow_id: str,
        step_name: str,
        trigger: NotificationTrigger,
        context: dict[str, Any],
        template: str | None,
    ) -> str:
        """Format markdown body for a workflow step notification."""
        if template:
            return template.format(
                workflow_id=workflow_id,
                step_name=step_name,
                trigger=trigger,
                **context,
            )

        lines = [
            f"**Workflow:** `{workflow_id}`",
            f"**Step:** `{step_name}`",
            f"**Trigger:** `{trigger.name}`",
        ]
        if "error" in context:
            lines.append(f"**Error:** {context['error']}")
        if "duration_seconds" in context:
            lines.append(f"**Duration:** {context['duration_seconds']:.2f}s")

        return "\n".join(lines)


__all__ = [
    "NotificationDispatcher",
]
