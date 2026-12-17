"""Unit tests for worker agent environment helpers."""

from hexaqueue_worker.adapters.agent.env import WorkerAgentConfig


def test_worker_agent_config_defaults() -> None:
    """Verify WorkerAgentConfig constructs with defaults."""
    cfg = WorkerAgentConfig()
    assert cfg.controller_url
