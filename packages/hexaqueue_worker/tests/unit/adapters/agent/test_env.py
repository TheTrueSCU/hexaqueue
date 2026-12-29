"""Unit tests for worker agent environment helpers."""

from hexaqueue_worker.adapters.agent.env import WorkerAgentConfig


def test_worker_agent_config_defaults() -> None:
    """Verify WorkerAgentConfig constructs with defaults."""
    cfg = WorkerAgentConfig()
    assert cfg.controller_url


def test_build_task_env_applies_ocpus_cap(tmp_path: object) -> None:
    """Verify _build_task_env sets thread/worker caps when ocpus is specified."""
    from pathlib import Path

    from hexaqueue_worker.adapters.agent.env import _build_task_env

    workspace = Path(str(tmp_path))
    env = _build_task_env(workspace, ocpus=3)
    for key in (
        "PYTEST_XDIST_AUTO_NUM_WORKERS",
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "RAYON_NUM_THREADS",
    ):
        assert env[key] == "3"

    # Explicit task_env overrides take precedence
    override_env = _build_task_env(
        workspace,
        task_env={"PYTEST_XDIST_AUTO_NUM_WORKERS": "1"},
        ocpus=3,
    )
    assert override_env["PYTEST_XDIST_AUTO_NUM_WORKERS"] == "1"
    assert override_env["OMP_NUM_THREADS"] == "3"


def test_worker_agent_config_from_env_sets_provider_label(monkeypatch: object) -> None:
    """Verify HEXAQUEUE_WORKER_PROVIDER populates normalized labels['provider']."""
    import pytest

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    monkeypatch.setenv("HEXAQUEUE_WORKER_PROVIDER", "  GCP  ")
    cfg = WorkerAgentConfig.from_env()
    assert cfg.labels["provider"] == "gcp"

    monkeypatch.delenv("HEXAQUEUE_WORKER_PROVIDER", raising=False)
    default_cfg = WorkerAgentConfig.from_env()
    assert "provider" not in default_cfg.labels
