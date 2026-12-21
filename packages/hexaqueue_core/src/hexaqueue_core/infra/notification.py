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
from dataclasses import dataclass
from typing import Any, Literal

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
    UserNotificationPreferences,
    _mask_apprise_url,
)
from hexaqueue_core.domain.run import RunSpec


@dataclass
class _TargetCircuitState:
    """Per-target delivery circuit breaker state."""

    state: Literal["closed", "open", "half_open"] = "closed"
    failure_count: int = 0
    next_probe_at: float = 0.0
    probe_in_flight: bool = False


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
        circuit_base_cooldown: float = 300.0,
        circuit_max_cooldown: float = 3600.0,
    ) -> None:
        """Initialize notification dispatcher.

        Args:
            notification_port: Underlying Hexastack NotificationPort adapter
                (e.g. AppriseNotificationAdapter, StdoutNotificationAdapter).
            default_policies: Global fallback policies applied if entities define none.
            routing: Category-routed Apprise configuration and deduplication cooldown.
            clock: Monotonic clock callable for operational alert deduplication.
            logger: Optional DI LoggingPort for delivery diagnostics.
            circuit_base_cooldown: Initial circuit-open cooldown in seconds (default 300s / 5m).
            circuit_max_cooldown: Maximum capped circuit-open cooldown in seconds (default 3600s / 60m).
        """
        self._port = notification_port
        self._default_policies = list(default_policies or [])
        self._default_job_policies = list(default_policies or [])
        self._routing = routing or NotificationRoutingConfig()
        self._clock = clock
        self._logger = logger
        self._circuit_base_cooldown = max(0.0, circuit_base_cooldown)
        self._circuit_max_cooldown = max(
            self._circuit_base_cooldown, circuit_max_cooldown
        )
        self._dedup_lock = threading.Lock()
        self._last_ops_alerts: dict[tuple[NotificationAlertCategory, str], float] = {}
        self._circuit_lock = threading.Lock()
        self._circuits: dict[str, _TargetCircuitState] = {}
        self._user_prefs_lock = threading.Lock()
        self._user_preferences: dict[str, UserNotificationPreferences] = {}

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
        """Update active routing configuration and default run/job fallback policies at runtime."""
        self._routing = routing
        if routing.runs_default and routing.run_triggers != NotificationTrigger.NONE:
            self._default_policies = [
                NotificationPolicy(
                    targets=list(routing.runs_default),
                    triggers=routing.run_triggers,
                )
            ]
        else:
            self._default_policies = []
        if routing.runs_default and routing.job_triggers != NotificationTrigger.NONE:
            self._default_job_policies = [
                NotificationPolicy(
                    targets=list(routing.runs_default),
                    triggers=routing.job_triggers,
                )
            ]
        else:
            self._default_job_policies = []

    def set_user_preferences(self, prefs: UserNotificationPreferences) -> None:
        """Register or update per-user notification filter preferences at runtime."""
        with self._user_prefs_lock:
            self._user_preferences[prefs.user_id] = prefs

    def get_user_preferences(self, user_id: str) -> UserNotificationPreferences | None:
        """Return registered notification preferences for ``user_id``, if any."""
        with self._user_prefs_lock:
            return self._user_preferences.get(user_id)

    def remove_user_preferences(self, user_id: str) -> bool:
        """Remove registered notification preferences for ``user_id``."""
        with self._user_prefs_lock:
            return self._user_preferences.pop(user_id, None) is not None

    def list_user_preferences(self) -> list[UserNotificationPreferences]:
        """Return all registered per-user notification preferences."""
        with self._user_prefs_lock:
            return list(self._user_preferences.values())

    def circuit_states(self) -> dict[str, dict[str, Any]]:
        """Return masked per-target circuit breaker states for diagnostics."""
        with self._circuit_lock:
            return {
                ("__default__" if key == "__default__" else _mask_apprise_url(key)): {
                    "state": entry.state,
                    "failure_count": entry.failure_count,
                    "next_probe_at": entry.next_probe_at,
                }
                for key, entry in self._circuits.items()
            }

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
        if (
            category == NotificationAlertCategory.OPS_INFO
            and not self._routing.ops_info_enabled
        ):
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

        return self._deliver_notification(
            title=title,
            body=body,
            priority=priority,
            tags=list(tags or [category.value, "hexaqueue"]),
            targets=targets,
        )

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

        policies = job.notifications or self._default_job_policies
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

        results.extend(
            self._dispatch_user_filtered_event(
                entity_kind="job",
                trigger=trigger,
                owner_id=job.owner,
                title=f"[Hexaqueue] Job {job.name} ({job.id}): {trigger.name}",
                body=self._format_job_body(job, trigger, context, None),
                tags=[trigger.name.lower(), "job", "hexaqueue"],
            )
        )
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

        results.extend(
            self._dispatch_user_filtered_event(
                entity_kind="run",
                trigger=trigger,
                owner_id=run.owner,
                title=f"[Hexaqueue] Run {run.name} ({run.id}): {trigger.name}",
                body=self._format_run_body(run, trigger, context, None),
                tags=[trigger.name.lower(), "run", "hexaqueue"],
            )
        )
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

    def _dispatch_user_filtered_event(
        self,
        *,
        entity_kind: Literal["run", "job", "step"],
        trigger: NotificationTrigger,
        owner_id: str | None,
        title: str,
        body: str,
        tags: list[str],
    ) -> list[bool]:
        """Evaluate registered per-user preferences and deliver matching alerts."""
        with self._user_prefs_lock:
            all_prefs = list(self._user_preferences.values())
        if not all_prefs:
            return []
        priority = (
            NotificationPriority.HIGH
            if trigger in NotificationTrigger.ERRORS
            else NotificationPriority.NORMAL
        )
        results: list[bool] = []
        for prefs in all_prefs:
            if not prefs.matches_event(
                entity_kind=entity_kind,
                trigger=trigger,
                owner_id=owner_id,
            ):
                continue
            delivered = self._deliver_notification(
                title=title,
                body=body,
                priority=priority,
                tags=tags,
                targets=prefs.targets,
            )
            results.append(delivered)
        return results

    def _allow_target(self, target_key: str, now: float) -> bool:
        """Check and update per-target circuit breaker before a delivery attempt."""
        with self._circuit_lock:
            entry = self._circuits.get(target_key)
            if entry is None or entry.state == "closed":
                return True
            if entry.state == "open":
                if now >= entry.next_probe_at:
                    entry.state = "half_open"
                    entry.probe_in_flight = True
                    return True
                return False
            if entry.probe_in_flight:
                return False
            entry.probe_in_flight = True
            return True

    def _record_target_success(self, target_key: str) -> None:
        """Close the per-target circuit breaker after a successful delivery."""
        with self._circuit_lock:
            entry = self._circuits.get(target_key)
            if entry is not None:
                entry.state = "closed"
                entry.failure_count = 0
                entry.next_probe_at = 0.0
                entry.probe_in_flight = False

    def _record_target_failure(self, target_key: str, now: float) -> None:
        """Open the per-target circuit breaker with bounded exponential backoff."""
        with self._circuit_lock:
            entry = self._circuits.setdefault(target_key, _TargetCircuitState())
            entry.failure_count += 1
            entry.state = "open"
            entry.probe_in_flight = False
            cooldown = min(
                self._circuit_max_cooldown,
                self._circuit_base_cooldown * (3.0 ** (entry.failure_count - 1)),
            )
            entry.next_probe_at = now + cooldown

    def _deliver_single_target(
        self,
        *,
        target_key: str,
        targets_arg: list[str] | None,
        title: str,
        body: str,
        priority: NotificationPriority,
        tags: list[str],
    ) -> bool:
        """Deliver to a single target (or default port) guarded by its circuit breaker."""
        if self._port is None:
            return False
        now = self._clock()
        if not self._allow_target(target_key, now):
            return False
        try:
            ok = bool(
                self._port.notify(
                    title=title,
                    body=body,
                    priority=priority,
                    tags=tags,
                    targets=targets_arg,
                )
            )
        except Exception as exc:  # noqa: BLE001
            if self._logger is not None:
                self._logger.debug(
                    f"Notification delivery failed ({target_key}): {exc}"
                )
            self._record_target_failure(target_key, now)
            return False
        if ok:
            self._record_target_success(target_key)
        else:
            self._record_target_failure(target_key, now)
        return ok

    def _deliver_notification(
        self,
        title: str,
        body: str,
        priority: NotificationPriority,
        tags: list[str],
        targets: list[str],
    ) -> bool:
        """Deliver notification payload to underlying NotificationPort with per-target isolation.

        Args:
            title: Headline or alert summary.
            body: Markdown or plaintext diagnostic body.
            priority: Notification urgency level.
            tags: Categorical tags for matching providers.
            targets: Destination URLs for ad-hoc routing.

        Returns:
            True if delivered to at least one target, False otherwise.

        Notes/Architectural Intent:
            Passes each destination target individually to `NotificationPort.notify(..., targets=[target])`
            guarded by a per-target circuit breaker so rate-limits (e.g. HTTP 429 on ntfy.sh)
            on one topic never suppress other targets or categories.
        """
        if self._port is None:
            return False

        if not targets:
            return self._deliver_single_target(
                target_key="__default__",
                targets_arg=None,
                title=title,
                body=body,
                priority=priority,
                tags=tags,
            )

        any_delivered = False
        for target in targets:
            if self._deliver_single_target(
                target_key=target,
                targets_arg=[target],
                title=title,
                body=body,
                priority=priority,
                tags=tags,
            ):
                any_delivered = True
        return any_delivered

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

        run_state_val = context.get("run_state") or run.state.value
        run_outcome_val = context.get(
            "run_outcome", run.outcome.value if run.outcome else None
        )
        lines = [
            f"**Run:** `{run.name}` (`{run.id}`)",
            f"**Trigger:** `{trigger.name}`",
            f"**Current State:** `{run_state_val}`",
        ]
        if run_outcome_val:
            lines.append(f"**Outcome:** `{run_outcome_val}`")
        total_jobs = context["total_jobs"] if "total_jobs" in context else len(run.jobs)
        lines.append(f"**Total Jobs:** {total_jobs}")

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
