"""Notification settings and user preference CQRS contracts."""

from hexastack_core.domain import Command, Query
from pydantic import ConfigDict, Field

from hexaqueue_core.domain.notification import (
    NotificationAlertCategory,
    NotificationOwnershipScope,
    NotificationTrigger,
)


class GetNotificationSettingsQuery(Query):
    """Query to retrieve effective category-routed notification settings (secrets masked)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(default=False, description="Administrative elevation flag")
    user_id: str = Field(default="default", description="Requesting user identity")


class GetUserNotificationPreferencesQuery(Query):
    """Query to retrieve a user's personal notification filter preferences (secrets masked)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(default=False, description="Administrative elevation flag")
    user_id: str = Field(default="default", description="Target user identity")


class UpdateNotificationSettingsCommand(Command):
    """Command to update and persist category-routed Apprise notification settings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    budget: list[str] = Field(default_factory=list, description="Budget alert URLs")
    cooldown_seconds: float = Field(
        default=300.0, ge=0.0, description="Deduplication cooldown in seconds"
    )
    elevate: bool = Field(default=False, description="Administrative elevation flag")
    job_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.NONE,
        description="Default lifecycle triggers for runs_default job-level alerts",
    )
    ops_critical: list[str] = Field(
        default_factory=list, description="Critical ops alert URLs"
    )
    ops_info: list[str] = Field(
        default_factory=list, description="Informational ops alert URLs"
    )
    ops_info_enabled: bool = Field(
        default=True, description="Whether ops_info alerts are dispatched"
    )
    run_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.ERRORS,
        description="Default lifecycle triggers for runs_default run-level alerts",
    )
    runs_default: list[str] = Field(
        default_factory=list, description="Default run/job fallback URLs"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class UpdateUserNotificationPreferencesCommand(Command):
    """Command to update and persist a user's personal notification filter preferences."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(default=False, description="Administrative elevation flag")
    enabled: bool = Field(default=True, description="Enable personal notifications")
    job_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.NONE,
        description="Bitwise lifecycle triggers for job-level alerts",
    )
    owner_ids: list[str] = Field(
        default_factory=list,
        description="Explicit owner IDs to follow in addition to user_id",
    )
    ownership_scope: NotificationOwnershipScope = Field(
        default=NotificationOwnershipScope.MINE,
        description="Ownership scope filter (mine, project, all)",
    )
    project_ids: list[str] = Field(
        default_factory=list,
        description="Project IDs matched when ownership_scope is 'project'",
    )
    run_triggers: NotificationTrigger = Field(
        default=NotificationTrigger.TERMINAL,
        description="Bitwise lifecycle triggers for run-level alerts",
    )
    targets: list[str] = Field(
        default_factory=list,
        description="Personal Apprise destination URIs",
    )
    user_id: str = Field(default="default", description="Target user identity")


class SendTestNotificationCommand(Command):
    """Command to dispatch a synthetic test notification to a configured category."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: NotificationAlertCategory = Field(
        default=NotificationAlertCategory.OPS_CRITICAL,
        description="Target routing category to test",
    )
    elevate: bool = Field(default=False, description="Administrative elevation flag")
    message: str | None = Field(
        default=None, description="Optional custom test message body"
    )
    user_id: str = Field(default="default", description="Requesting user identity")
