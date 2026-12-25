"""Optuna distributed trial runner delegating objective evaluations to Hexaqueue.

Notes/Architectural Intent:
    Coordinates ``ask()`` / ``tell()`` state on the driver study while
    executing objective evaluations concurrently through ``HexaqueueExecutor``,
    avoiding centralized RDBMS lock contention across worker nodes. Loads
    ``optuna`` lazily via ``require_dependency``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from hexaqueue_core.utils.imports import require_dependency
from hexaqueue_executors.adapters.futures import HexaqueueExecutor
from hexaqueue_executors.ports.executor import ExecutorTransportPort


def _run_single_trial(
    objective: Callable[[Any], Any],
    trial: Any,
    trial_pruned_exc: type[BaseException],
) -> tuple[str, Any]:
    """Execute one Optuna objective invocation and classify its outcome."""
    try:
        value = objective(trial)
    except trial_pruned_exc:
        return ("PRUNED", None)
    except Exception as exc:
        return ("FAIL", f"{type(exc).__name__}: {exc}")
    return ("COMPLETE", value)


class HexaqueueStudyRunner:
    """Distributed Optuna study optimizer backed by ``HexaqueueExecutor``.

    Notes/Architectural Intent:
        Uses Optuna's ask-and-tell API in bounded batches so parameter
        proposals and pruning decisions (``TrialPruned``) remain consistent
        while trial evaluations run in parallel across Hexaqueue workers.
    """

    def __init__(
        self,
        study: Any,
        *,
        cluster_url: str = "http://localhost:8000",
        pool: str | None = None,
        team_id: str | None = None,
        poll_interval_seconds: float = 0.05,
        transport: ExecutorTransportPort | None = None,
    ) -> None:
        """Initialize the study runner.

        Args:
            study: Optuna ``Study`` instance managing suggestions and history.
            cluster_url: Base URL of the Hexaqueue controller.
            pool: Optional compute pool name.
            team_id: Optional team identifier for ``TEAM``-scoped execution.
            poll_interval_seconds: Polling cadence for remote task status.
            transport: Optional custom ``ExecutorTransportPort`` (e.g. in-memory).
        """
        self._study = study
        self._cluster_url = cluster_url
        self._pool = pool
        self._team_id = team_id
        self._poll_interval_seconds = poll_interval_seconds
        self._transport = transport

    def optimize(
        self,
        objective: Callable[[Any], Any],
        *,
        n_trials: int,
        n_jobs: int = 1,
    ) -> Any:
        """Optimize ``objective`` across ``n_trials`` in parallel batches.

        Args:
            objective: Callable accepting an Optuna ``Trial`` and returning a score.
            n_trials: Total number of trials to run.
            n_jobs: Maximum concurrent trials per batch.

        Returns:
            The underlying Optuna ``Study`` after optimization completes.

        Raises:
            MissingDependencyError: If ``optuna`` is not installed.
            ValueError: If ``n_trials < 0`` or ``n_jobs < 1``.
        """
        if n_trials < 0:
            raise ValueError("n_trials must be >= 0")
        if n_jobs < 1:
            raise ValueError("n_jobs must be >= 1")

        optuna = require_dependency(
            "optuna",
            extra="optuna",
            package="hexaqueue-executors",
            feature_name="Optuna distributed study runner",
        )
        trial_pruned_exc = optuna.TrialPruned
        trial_state = optuna.trial.TrialState

        remaining = n_trials
        with HexaqueueExecutor(
            cluster_url=self._cluster_url,
            pool=self._pool,
            team_id=self._team_id,
            max_workers=n_jobs,
            poll_interval_seconds=self._poll_interval_seconds,
            transport=self._transport,
            close_transport=self._transport is None,
        ) as executor:
            while remaining > 0:
                batch_size = min(remaining, n_jobs)
                trials = [self._study.ask() for _ in range(batch_size)]
                futures = [
                    (
                        trial,
                        executor.submit(
                            _run_single_trial,
                            objective,
                            trial,
                            trial_pruned_exc,
                        ),
                    )
                    for trial in trials
                ]
                for trial, fut in futures:
                    status, payload = fut.result()
                    if status == "COMPLETE":
                        self._study.tell(trial, payload)
                    elif status == "PRUNED":
                        self._study.tell(trial, state=trial_state.PRUNED)
                    else:
                        self._study.tell(trial, state=trial_state.FAIL)
                remaining -= batch_size

        return self._study


__all__ = [
    "HexaqueueStudyRunner",
]
