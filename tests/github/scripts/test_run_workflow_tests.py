"""Unit tests for ``.github/scripts/run_workflow_tests.py``.

Notes/Architectural Intent:
    Covers ``--tier`` parsing (including invalid tier rejection), short-circuiting
    on non-zero tier exit codes, graceful skipping when optional binaries are
    absent, and negative ``BlastRadiusScenario`` assertions.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

import pytest

from tests.ci.test_workflows import (
    BlastRadiusScenario,
    _load_ci_yaml,
    simulate_ci_blast_radius,
)

if TYPE_CHECKING:
    from _pytest.capture import CaptureFixture
    from _pytest.monkeypatch import MonkeyPatch


def test_expand_tiers_ordering_and_negative_case(
    load_gh_script: Callable[[str], ModuleType],
) -> None:
    """Verify --tier expansion preserves canonical order and rejects invalid tiers."""
    runner = load_gh_script("run_workflow_tests")
    assert runner._expand_tiers(None) == ["logic", "lint", "graph"]
    assert runner._expand_tiers(["graph,logic"]) == ["logic", "graph"]
    assert runner._expand_tiers(["deep", "logic"]) == ["logic", "deep"]
    assert runner._expand_tiers(["all"]) == ["logic", "lint", "graph", "deep"]

    with pytest.raises(ValueError, match="Unknown tier 'bogus'"):
        runner._expand_tiers(["logic", "bogus"])


def test_main_short_circuits_on_tier_failure(
    monkeypatch: MonkeyPatch,
    load_gh_script: Callable[[str], ModuleType],
) -> None:
    """Verify main() stops immediately when a tier returns a non-zero exit code."""
    runner = load_gh_script("run_workflow_tests")
    called: list[str] = []

    def _fake_run_tier(tier: str, _repo_root: Path) -> int:
        called.append(tier)
        return 2 if tier == "lint" else 0

    monkeypatch.setattr(runner, "_run_tier", _fake_run_tier)
    rc = runner.main(["--tier", "logic", "lint", "graph"])
    assert rc == 2
    assert called == ["logic", "lint"]


def test_run_tier_skips_gracefully_when_optional_tools_missing(
    monkeypatch: MonkeyPatch,
    capsys: CaptureFixture[str],
    request: pytest.FixtureRequest,
    load_gh_script: Callable[[str], ModuleType],
) -> None:
    """Verify lint and deep tiers skip cleanly when external binaries are absent."""
    runner = load_gh_script("run_workflow_tests")
    repo_root = Path(request.config.rootpath)

    monkeypatch.setattr(runner, "_resolve_tool", lambda _name: None)
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(
        runner.Path,
        "exists",
        lambda self: (
            False if str(self) == "/var/run/docker.sock" else Path.exists(self)
        ),
    )

    assert runner._run_tier("lint", repo_root) == 0
    assert runner._run_tier("deep", repo_root) == 0
    out = capsys.readouterr().out
    assert "actionlint not installed; skipping" in out
    assert "neither Docker nor wrkflw available; skipping" in out


def test_negative_blast_radius_scenarios(request: pytest.FixtureRequest) -> None:
    """Verify negative BlastRadiusScenario expectations catch misconfigured gating."""
    ci_data = _load_ci_yaml(Path(request.config.rootpath))

    # Docs-only PR must NOT trigger iac-gate, e2e-a11y, diagrams, or ci-workflow-tests
    docs_only = BlastRadiusScenario(
        name="negative-docs-only",
        files_changed=("README.md",),
        mutation_has_affected=False,
    )
    docs_jobs, docs_local, docs_deferred = simulate_ci_blast_radius(ci_data, docs_only)
    assert docs_local is False
    assert docs_deferred is False
    for forbidden in (
        "iac-gate",
        "e2e-a11y",
        "architecture-diagrams",
        "ci-workflow-tests",
    ):
        assert forbidden not in docs_jobs

    # ci:skip-mutation must suppress mutation-verification even with affected packages
    skip_mut = BlastRadiusScenario(
        name="negative-skip-mutation",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        labels=("ci:skip-mutation",),
        mutation_has_affected=True,
    )
    skip_jobs, _, _ = simulate_ci_blast_radius(ci_data, skip_mut)
    assert "mutation-verification" not in skip_jobs

    # Push to main must suppress both mutation-verification and architecture-diagrams
    push_main = BlastRadiusScenario(
        name="negative-push-main",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        event_name="push",
        mutation_has_affected=True,
    )
    push_jobs, _, _ = simulate_ci_blast_radius(ci_data, push_main)
    assert "mutation-verification" not in push_jobs
    assert "architecture-diagrams" not in push_jobs

    # Async CI + ci:local-only must NOT defer ci-success to ci-finalize.yml
    async_local = BlastRadiusScenario(
        name="negative-async-local-only",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        labels=("ci:local-only",),
        async_ci=True,
    )
    _, async_local_flag, async_deferred = simulate_ci_blast_radius(ci_data, async_local)
    assert async_local_flag is True
    assert async_deferred is False
