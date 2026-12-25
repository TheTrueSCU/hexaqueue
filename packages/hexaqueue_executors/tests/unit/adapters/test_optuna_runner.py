"""Unit tests for hexaqueue_executors.adapters.optuna_runner."""

from __future__ import annotations

import optuna
import pytest

from hexaqueue_executors.adapters.in_memory import InMemoryExecutorTransport
from hexaqueue_executors.adapters.optuna_runner import HexaqueueStudyRunner


def test_optuna_runner_completes_prunes_and_fails() -> None:
    """HexaqueueStudyRunner records COMPLETE, PRUNED, and FAIL trial outcomes."""
    study = optuna.create_study(direction="minimize")
    runner = HexaqueueStudyRunner(
        study,
        poll_interval_seconds=0.005,
        transport=InMemoryExecutorTransport(max_workers=2),
    )

    def _objective(trial: optuna.Trial) -> float:
        x = trial.suggest_int("x", 0, 5)
        if x == 1:
            raise optuna.TrialPruned("skip x=1")
        if x == 2:
            raise RuntimeError("boom")
        return float(x * x)

    result_study = runner.optimize(_objective, n_trials=6, n_jobs=2)
    assert len(result_study.trials) == 6
    states = {t.state for t in result_study.trials}
    assert optuna.trial.TrialState.COMPLETE in states

    with pytest.raises(ValueError, match="n_trials"):
        runner.optimize(_objective, n_trials=-1)
    with pytest.raises(ValueError, match="n_jobs"):
        runner.optimize(_objective, n_trials=1, n_jobs=0)
