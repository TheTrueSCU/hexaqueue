"""Notification trigger flags, policy models, and lifecycle event mappers.

Notes/Architectural Intent:
    Provides domain-level abstractions for multi-granular event notifications
    across runs, jobs, and workflow steps. Implements bitwise trigger flags
    (IntFlag) supporting flexible composition (e.g. ERRORS | COMPLETED),
    lossless serialization, and deterministic mapping from cluster state transitions.
"""

from __future__ import annotations

import os
from enum import IntFlag, StrEnum, auto
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from hexastack_core.ports.notification import NotificationPriority
from pydantic import BaseModel, ConfigDict, Field, field_validator

from hexaqueue_core.domain.lifecycle import (
    JobState,
    RunOutcome,
    RunState,
    TerminalOutcome,
)


def _tokenize_trigger_string(value: str) -> list[str]:
    """Tokenize comma or pipe separated trigger strings."""
    tokens = [value]
    for delim in (",", "|"):
        tokens = [part for token in tokens for part in token.split(delim)]
    return [t.strip().upper() for t in tokens if t.strip()]


def _resolve_single_trigger(
    name: str, trigger_cls: type[NotificationTrigger]
) -> NotificationTrigger:
    """Resolve a single string token to a NotificationTrigger member."""
    member = getattr(trigger_cls, name, None)
    if isinstance(member, trigger_cls):
        return member
    valid_names = [m.name for m in trigger_cls]
    raise ValueError(
        f"Unknown notification trigger '{name}'. Valid triggers: {valid_names}"
    )


class NotificationTrigger(IntFlag):
    """Bitwise lifecycle triggers activating notification policies.

    Notes/Architectural Intent:
        Inherits from IntFlag to enable bitwise combination (e.g. FAILED | TIMED_OUT),
        sub-millisecond membership testing, compact bitmask wire-format serialization,
        and convenient string alias expansion (e.g. ERRORS, TERMINAL, ALL).
    """

    NONE = 0
    SUBMITTED = auto()
    STARTED = auto()
    RESUMED = auto()
    COMPLETED = auto()
    FAILED = auto()
    CANCELLED = auto()
    TIMED_OUT = auto()
    PREEMPTED = auto()

    # Pre-defined composite bitmasks
    ERRORS = FAILED | TIMED_OUT | PREEMPTED
    TERMINAL = COMPLETED | CANCELLED | ERRORS
    ALL = SUBMITTED | STARTED | RESUMED | TERMINAL

    @classmethod
    def parse(
        cls, value: str | int | NotificationTrigger | list[Any]
    ) -> NotificationTrigger:
        """Parse arbitrary user input (string, int, list, or enum) into a NotificationTrigger flag.

        Args:
            value: A single string ('COMPLETED,FAILED' or 'ERRORS'), integer bitmask,
                existing NotificationTrigger instance, or list of trigger names/instances.

        Returns:
            Resolved composite NotificationTrigger.

        Raises:
            ValueError: If an unknown trigger name or invalid format is provided.
        """
        if isinstance(value, cls):
            return value
        if isinstance(value, int):
            return cls(value)
        if isinstance(value, list):
            result = cls.NONE
            for item in value:
                result |= cls.parse(item)
            return result
        if isinstance(value, str):
            return cls._parse_str(value)

        raise ValueError(
            f"Cannot parse NotificationTrigger from type {type(value).__name__}: {value}"
        )

    @classmethod
    def _parse_str(cls, value: str) -> NotificationTrigger:
        """Parse string representations into composite trigger flags."""
        clean_str = value.strip()
        if not clean_str:
            return cls.NONE
        if clean_str.isdigit():
            return cls(int(clean_str))

        result = cls.NONE
        for token in _tokenize_trigger_string(clean_str):
            result |= _resolve_single_trigger(token, cls)
        return result

    def matches(self, trigger: NotificationTrigger) -> bool:
        """Check whether this composite flag matches an active single trigger event.

        Args:
            trigger: The single lifecycle event trigger to evaluate.

        Returns:
            True if the trigger bit is set within this flag, False otherwise.
        """
        return bool(self.value & trigger.value)


class NotificationPolicy(BaseModel):
    """Specification for dispatching alerts when lifecycle triggers fire.

    Args:
        targets: List of Apprise-compatible service destination URIs
            (e.g. 'slack://...', 'mailto://...', 'ntfy://...').
        triggers: Bitwise triggers that activate notification delivery.
        priority: Baseline urgency priority passed to NotificationPort.
        escalate_on_error: Automatically elevate priority to HIGH or EMERGENCY
            on failure or timeout outcomes.
        tags: Optional categorization tags or channel topics.
        template: Optional custom markdown/plaintext body template.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    targets: list[str] = Field(
        default_factory=list,
        description="Destination service URIs (e.g. slack://token/channel, mailto://user@domain)",
    )
    triggers: NotificationTrigger = Field(
        default=NotificationTrigger.ERRORS,
        description="Bitwise lifecycle triggers that activate this policy",
    )
    priority: NotificationPriority = Field(
        default=NotificationPriority.NORMAL,
        description="Default semantic urgency level",
    )
    escalate_on_error: bool = Field(
        default=True,
        description="Whether to elevate priority to HIGH/EMERGENCY on failure or timeout",
    )
    tags: list[str] = Field(
        default_factory=list,
        description="Categorization tags or channel targets",
    )
    template: str | None = Field(
        default=None,
        description="Optional custom message template",
    )

    @field_validator("triggers", mode="before")
    @classmethod
    def _validate_triggers(cls, value: Any) -> NotificationTrigger:
        """Coerce strings, ints, and lists into a validated NotificationTrigger flag."""
        return NotificationTrigger.parse(value)

    @field_validator("targets")
    @classmethod
    def _validate_targets(cls, value: list[str]) -> list[str]:
        """Strip whitespace and reject empty destination URIs."""
        return [t.strip() for t in value if t.strip()]


def map_lifecycle_to_trigger(
    state: JobState | RunState,
    outcome: TerminalOutcome | RunOutcome | None = None,
) -> NotificationTrigger | None:
    """Deterministically map a lifecycle state and outcome to a NotificationTrigger.

    Args:
        state: Current JobState or RunState.
        outcome: Optional terminal outcome if state is DONE.

    Returns:
        Matching NotificationTrigger if the state change corresponds to a monitored event,
        or None if the state is transient/unmonitored.

    Notes/Architectural Intent:
        Decouples internal state machine representations from notification trigger bits.
    """
    if state in (JobState.SUBMITTED, RunState.SUBMITTED):
        return NotificationTrigger.SUBMITTED
    if state in (JobState.RUNNING, RunState.RUNNING):
        return NotificationTrigger.STARTED
    if state in (JobState.DONE, RunState.DONE, RunState.BLOCKED):
        if outcome in (TerminalOutcome.COMPLETED, RunOutcome.SUCCEEDED):
            return NotificationTrigger.COMPLETED
        if outcome in (
            TerminalOutcome.FAILED,
            RunOutcome.FAILED,
            RunOutcome.PARTIALLY_FAILED,
        ):
            return NotificationTrigger.FAILED
        if outcome in (TerminalOutcome.CANCELLED, RunOutcome.CANCELLED):
            return NotificationTrigger.CANCELLED
        if outcome == TerminalOutcome.TIMED_OUT:
            return NotificationTrigger.TIMED_OUT
        if outcome == TerminalOutcome.PREEMPTED:
            return NotificationTrigger.PREEMPTED

    return None


class NotificationAlertCategory(StrEnum):
    """Alert routing categories mapping operational events to Apprise channel lists."""

    OPS_CRITICAL = "ops_critical"
    OPS_INFO = "ops_info"
    BUDGET = "budget"
    RUNS_DEFAULT = "runs_default"


def _parse_url_list(raw: str | None) -> list[str]:
    """Parse comma-separated Apprise URLs into a stripped list."""
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def _mask_apprise_url(url: str) -> str:
    """Mask embedded credentials and path tokens in an Apprise URI for safe read APIs."""
    cleaned = url.strip()
    if not cleaned:
        return cleaned
    if "://" not in cleaned:
        return "********"
    parsed = urlsplit(cleaned)
    netloc = parsed.netloc
    if "@" in netloc:
        _, host = netloc.rsplit("@", 1)
        netloc = f"********@{host}"
    path = "/********" if parsed.path and parsed.path != "/" else parsed.path
    return urlunsplit((parsed.scheme, netloc, path, "", ""))


class NotificationOwnershipScope(StrEnum):
    """Ownership scope controlling whose runs/jobs trigger user notifications."""

    MINE = "mine"
    PROJECT = "project"
    ALL = "all"


class UserNotificationPreferences(BaseModel):
    """Per-user notification filter and delivery preferences.

    Args:
        user_id: Authenticated user identity owning these preferences.
        enabled: Master toggle for this user's personal notifications.
        targets: Personal Apprise destination URIs (e.g. ``ntfy://...``, ``slack://...``).
        run_triggers: Bitwise lifecycle triggers for run-level alerts (``NONE`` disables run alerts).
        job_triggers: Bitwise lifecycle triggers for job-level alerts (``NONE`` disables job alerts).
        ownership_scope: Ownership filter (``mine``, ``project``, ``all``).
        project_ids: Project/team identifiers matched when ``ownership_scope == "project"``.
        owner_ids: Optional explicit owner identities to follow in addition to ``user_id``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    user_id: str = Field(min_length=1, description="User identity")
    enabled: bool = Field(default=True, description="Enable personal notifications")
    targets: list[str] = Field(
        default_factory=list,
        description="Personal Apprise destination URIs",
    )
    run_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.TERMINAL,
        description="Bitwise lifecycle triggers for run-level alerts (NONE to disable)",
    )
    job_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.NONE,
        description="Bitwise lifecycle triggers for job-level alerts (NONE to disable)",
    )
    ownership_scope: NotificationOwnershipScope = Field(
        default=NotificationOwnershipScope.MINE,
        description="Ownership scope filter (mine, project, all)",
    )
    project_ids: list[str] = Field(
        default_factory=list,
        description="Project IDs matched when ownership_scope is 'project'",
    )
    owner_ids: list[str] = Field(
        default_factory=list,
        description="Explicit owner IDs to follow (e.g. teammates or CI actors)",
    )

    @field_validator("run_triggers", "job_triggers", mode="before")
    @classmethod
    def _validate_triggers(cls, value: Any) -> NotificationTrigger:
        """Coerce strings, ints, and lists into a validated NotificationTrigger flag."""
        return NotificationTrigger.parse(value)

    @field_validator("targets", "project_ids", "owner_ids")
    @classmethod
    def _strip_items(cls, value: list[str]) -> list[str]:
        """Strip whitespace and reject empty items."""
        return [item.strip() for item in value if item.strip()]

    def masked(self) -> UserNotificationPreferences:
        """Return a copy with credentials/tokens masked in all personal target URLs."""
        return self.model_copy(
            update={"targets": [_mask_apprise_url(u) for u in self.targets]}
        )

    def matches_event(
        self,
        *,
        entity_kind: Literal["run", "job", "step"],
        trigger: NotificationTrigger,
        owner_id: str | None = None,
        project_id: str | None = None,
    ) -> bool:
        """Evaluate whether a lifecycle event matches this user's filter criteria.

        Args:
            entity_kind: Source entity type (``"run"``, ``"job"``, or ``"step"``).
            trigger: Fired lifecycle trigger.
            owner_id: Owner identity associated with the run/job.
            project_id: Optional project/team identifier associated with the run/job.

        Returns:
            True if the event passes enabled, per-entity trigger, and ownership filters.
        """
        if not self.enabled or not self.targets:
            return False
        if entity_kind == "run":
            if not self.run_triggers.matches(trigger):
                return False
        elif entity_kind == "job":
            if not self.job_triggers.matches(trigger):
                return False
        else:
            if not (
                self.run_triggers.matches(trigger) or self.job_triggers.matches(trigger)
            ):
                return False

        if self.ownership_scope == NotificationOwnershipScope.ALL:
            return True
        if owner_id == self.user_id or (
            owner_id is not None and owner_id in self.owner_ids
        ):
            return True
        if self.ownership_scope == NotificationOwnershipScope.PROJECT:
            return project_id is not None and project_id in self.project_ids
        return False


class NotificationRoutingConfig(BaseModel):
    """Category-routed Apprise notification targets and deduplication settings.

    Args:
        ops_critical: Apprise URLs for critical operational alerts (5xx, circuit OPEN, zero workers).
        ops_info: Apprise URLs for informational operational alerts (circuit CLOSED, intake toggle).
        budget: Apprise URLs for budget/daily-cap threshold and throttling alerts.
        runs_default: Fallback Apprise URLs for run/job submissions omitting explicit policies.
        cooldown_seconds: Minimum interval in seconds before repeating identical ops alerts.
        run_triggers: Default lifecycle triggers for ``runs_default`` run-level alerts.
        job_triggers: Default lifecycle triggers for ``runs_default`` job-level alerts.
        ops_info_enabled: Whether ``ops_info`` operational alerts are dispatched.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ops_critical: list[str] = Field(
        default_factory=list,
        description="Apprise target URLs for critical operational alerts",
    )
    ops_info: list[str] = Field(
        default_factory=list,
        description="Apprise target URLs for informational operational alerts",
    )
    budget: list[str] = Field(
        default_factory=list,
        description="Apprise target URLs for budget and daily cap alerts",
    )
    runs_default: list[str] = Field(
        default_factory=list,
        description="Default Apprise target URLs when run/job policies omit targets",
    )
    cooldown_seconds: float = Field(
        default=300.0,
        ge=0.0,
        description="Deduplication cooldown window in seconds for operational alerts",
    )
    run_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.ERRORS,
        description="Default lifecycle triggers for runs_default run-level alerts",
    )
    job_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.NONE,
        description="Default lifecycle triggers for runs_default job-level alerts",
    )
    ops_info_enabled: bool = Field(
        default=True,
        description="Whether informational operational alerts (ops_info) are dispatched",
    )

    @field_validator("run_triggers", "job_triggers", mode="before")
    @classmethod
    def _validate_default_triggers(cls, value: Any) -> NotificationTrigger:
        """Coerce strings, ints, and lists into a validated NotificationTrigger flag."""
        return NotificationTrigger.parse(value)

    @classmethod
    def from_env(cls) -> NotificationRoutingConfig:
        """Construct NotificationRoutingConfig from HEXAQUEUE_NOTIFY_* environment variables."""
        shared = _parse_url_list(os.environ.get("HEXAQUEUE_NOTIFY_URLS"))
        ops_urls = (
            _parse_url_list(os.environ.get("HEXAQUEUE_NOTIFY_OPS_URLS")) or shared
        )
        budget_urls = (
            _parse_url_list(os.environ.get("HEXAQUEUE_NOTIFY_BUDGET_URLS")) or shared
        )
        runs_urls = (
            _parse_url_list(os.environ.get("HEXAQUEUE_DEFAULT_RUN_NOTIFY_URLS"))
            or shared
        )
        raw_cooldown = os.environ.get(
            "HEXAQUEUE_NOTIFY_COOLDOWN_SECONDS", "300"
        ).strip()
        try:
            cooldown = max(0.0, float(raw_cooldown))
        except ValueError:
            cooldown = 300.0
        raw_run_triggers = os.environ.get("HEXAQUEUE_NOTIFY_RUN_TRIGGERS", "ERRORS")
        raw_job_triggers = os.environ.get("HEXAQUEUE_NOTIFY_JOB_TRIGGERS", "NONE")
        raw_ops_info = (
            os.environ.get("HEXAQUEUE_NOTIFY_OPS_INFO_ENABLED", "true").strip().lower()
        )
        return cls(
            ops_critical=ops_urls,
            ops_info=ops_urls,
            budget=budget_urls,
            runs_default=runs_urls,
            cooldown_seconds=cooldown,
            run_triggers=NotificationTrigger.parse(raw_run_triggers),
            job_triggers=NotificationTrigger.parse(raw_job_triggers),
            ops_info_enabled=raw_ops_info not in ("0", "false", "no", "off"),
        )

    def targets_for_category(self, category: NotificationAlertCategory) -> list[str]:
        """Return configured Apprise URLs for the requested alert category."""
        mapping: dict[NotificationAlertCategory, list[str]] = {
            NotificationAlertCategory.OPS_CRITICAL: self.ops_critical,
            NotificationAlertCategory.OPS_INFO: self.ops_info,
            NotificationAlertCategory.BUDGET: self.budget,
            NotificationAlertCategory.RUNS_DEFAULT: self.runs_default,
        }
        return list(mapping.get(category, []))

    def masked(self) -> NotificationRoutingConfig:
        """Return a copy with credentials/tokens masked in all target URLs."""
        return NotificationRoutingConfig(
            ops_critical=[_mask_apprise_url(u) for u in self.ops_critical],
            ops_info=[_mask_apprise_url(u) for u in self.ops_info],
            budget=[_mask_apprise_url(u) for u in self.budget],
            runs_default=[_mask_apprise_url(u) for u in self.runs_default],
            cooldown_seconds=self.cooldown_seconds,
            run_triggers=self.run_triggers,
            job_triggers=self.job_triggers,
            ops_info_enabled=self.ops_info_enabled,
        )


__all__ = [
    "map_lifecycle_to_trigger",
    "NotificationAlertCategory",
    "NotificationOwnershipScope",
    "NotificationPolicy",
    "NotificationRoutingConfig",
    "NotificationTrigger",
    "UserNotificationPreferences",
]
