"""Unit tests for autoscaler policy models."""

from hexaqueue_server.domain.autoscaler.policy import (
    BudgetStrategyMode,
    CreditPacingPolicy,
)


def test_credit_pacing_policy_defaults() -> None:
    """Verify CreditPacingPolicy constructs with default strategy."""
    pol = CreditPacingPolicy()
    assert pol.strategy in tuple(BudgetStrategyMode)
