"""Tenant budget settlement and reporting CQRS contracts."""

from typing import Any

from hexastack_core.domain import Command, Query
from pydantic import BaseModel, ConfigDict, Field


class SettleBudgetCommand(Command):
    """Command to settle consumption against project budget ledger.

    Args:
        project_id: Project identifier.
        amount_cents: Budget consumption amount in micro-units/cents.
        user_id: Identity of actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    actual_credits: float = Field(
        default=0.0, ge=0.0, description="Actual HQ credits consumed"
    )
    amount_cents: int = Field(default=0, ge=0, description="Settled consumption amount")
    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    project_id: str = Field(default="", description="Project identifier")
    reservation_id: str = Field(default="", description="Reservation hold token ID")
    user_id: str = Field(default="default", description="Requesting user identity")


class ReserveBudgetCommand(Command):
    """Command to place a pre-emptive budget hold for job execution.

    Args:
        tenant_id: Target tenant account identifier.
        job_id: Target job identifier.
        estimated_credits: Maximum credits to hold.
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    estimated_credits: float = Field(
        ge=0.0, description="Estimated maximum credits to hold"
    )
    job_id: str = Field(description="Job identifier")
    tenant_id: str = Field(description="Tenant or project account identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


class SettleSegmentCommand(Command):
    """Command to settle an incremental execution segment upon preemption.

    Args:
        reservation_id: Target reservation hold identifier.
        segment_credits: Credits consumed during this execution segment.
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    reservation_id: str = Field(description="Target reservation hold identifier")
    segment_credits: float = Field(
        ge=0.0, description="Credits consumed during this execution segment"
    )
    user_id: str = Field(default="default", description="Requesting user identity")


class ReleaseBudgetCommand(Command):
    """Command to release an active budget hold in full without billing.

    Args:
        reservation_id: Target reservation hold identifier.
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    reservation_id: str = Field(description="Target reservation hold identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


class GetTenantBalanceQuery(Query):
    """Query to retrieve tenant credit balance and active hold details.

    Args:
        tenant_id: Target tenant account identifier.
        user_id: Identity of requesting actor.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    tenant_id: str = Field(description="Tenant account identifier")
    user_id: str = Field(default="default", description="Requesting user identity")


class BudgetReportResponse(BaseModel):
    """Aggregated budget and burn rate analytics report.

    Args:
        window_hours: Rolling historical window in hours.
        total_spend_credits: Total settled HQ Credits across window.
        burn_rate_credits_per_hour: Average credits consumed per hour.
        total_reservations: Number of budget reservation records evaluated.
        by_tenant: Breakdown of spend by tenant or project account.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    burn_rate_credits_per_hour: float = Field(
        default=0.0, description="Average burn rate in credits per hour"
    )
    by_tenant: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Per-tenant aggregated spend and resource breakdown",
    )
    total_reservations: int = Field(
        default=0, description="Total reservation events processed"
    )
    total_spend_credits: float = Field(
        default=0.0, description="Total settled credits in time window"
    )
    window_hours: int = Field(description="Rolling time window in hours")


class GetBudgetReportQuery(Query):
    """Query to compute zero-copy columnar budget and spend projections.

    Args:
        tenant_id: Optional tenant or project filter.
        window_hours: Rolling historical analytics time window in hours.
        format: Desired export format ('json', 'arrow_ipc', 'parquet', 'csv').
        user_id: Natural requesting user identity.
        elevate: Explicit administrative privilege elevation flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    elevate: bool = Field(
        default=False, description="Explicit administrative elevation flag"
    )
    format: str = Field(
        default="json", description="Export format: json, arrow_ipc, parquet, csv"
    )
    tenant_id: str | None = Field(
        default=None, description="Optional tenant account filter"
    )
    user_id: str = Field(default="default", description="Requesting user identity")
    window_hours: int = Field(
        default=24, ge=1, description="Rolling time window in hours"
    )
