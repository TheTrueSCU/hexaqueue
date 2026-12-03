"""WorkflowTestCase suite for ``ci.yml``, ``ci-finalize.yml``, and ``action.yml``.

Notes/Architectural Intent:
    Implements ``hexaqueue#257`` by combining ``actionlint``, ``wrkflw``, and
    ``act -l`` workflow graph checks with deterministic path-filter and
    label-override assertions for ``ci:local-only``, ``ci:skip-mutation``,
    ``push`` vs ``pull_request``, and ``repository_dispatch``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml


@dataclass(frozen=True)
class WorkflowTestCase:
    """Declarative event & job-graph test case for a GitHub Actions workflow.

    Args:
        name: Human-readable test case identifier.
        workflow_file: Workflow filename under ``.github/workflows/``.
        event_name: GitHub Actions event name (e.g. ``pull_request``, ``push``).
        event_payload: Synthetic GitHub webhook payload written to a temp JSON file.
        expected_jobs: Job IDs expected in the ``act -l`` trigger graph.
    """

    name: str
    workflow_file: str
    event_name: str
    event_payload: dict[str, Any]
    expected_jobs: tuple[str, ...]


def _find_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    mise_shim = Path.home() / ".local" / "share" / "mise" / "shims" / name
    return str(mise_shim) if mise_shim.is_file() else None


def _repo_root(request: pytest.FixtureRequest) -> Path:
    return Path(request.config.rootpath)


def _load_ci_yaml(repo_root: Path) -> dict[str, Any]:
    ci_path = repo_root / ".github" / "workflows" / "ci.yml"
    return yaml.safe_load(ci_path.read_text(encoding="utf-8"))


def _extract_path_regexes(ci_data: dict[str, Any]) -> dict[str, re.Pattern[str]]:
    changes_steps = ci_data["jobs"]["changes"]["steps"]
    filter_step = next(s for s in changes_steps if s.get("id") == "filter")
    script = str(filter_step["run"])
    matches = re.findall(r"grep -qE '([^']+)'\s*;\s*then\s*\n\s*(\w+)=\"true\"", script)
    return {name: re.compile(pattern) for pattern, name in matches}


def test_actionlint_passes_all_workflows(request: pytest.FixtureRequest) -> None:
    """Verify ``actionlint`` passes with zero errors on all workflows."""
    actionlint_bin = _find_tool("actionlint")
    if actionlint_bin is None:
        pytest.skip("actionlint is not installed")
    res = subprocess.run(
        [actionlint_bin],
        cwd=_repo_root(request),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"actionlint failed:\n{res.stdout}\n{res.stderr}"


def test_wrkflw_validates_all_workflows(request: pytest.FixtureRequest) -> None:
    """Verify ``wrkflw validate`` accepts every workflow in ``.github/workflows/``."""
    wrkflw_bin = _find_tool("wrkflw")
    if wrkflw_bin is None:
        pytest.skip("wrkflw is not installed")
    res = subprocess.run(
        [wrkflw_bin, "validate"],
        cwd=_repo_root(request),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"wrkflw validate failed:\n{res.stdout}\n{res.stderr}"


WORKFLOW_CASES: list[WorkflowTestCase] = [
    WorkflowTestCase(
        name="pr-ci-graph",
        workflow_file="ci.yml",
        event_name="pull_request",
        event_payload={
            "pull_request": {
                "number": 257,
                "head": {"sha": "a" * 40, "ref": "feat/ci-tests"},
                "labels": [],
            }
        },
        expected_jobs=(
            "changes",
            "quality-gate",
            "iac-gate",
            "cluster-probe",
            "test-suite",
            "architecture-diagrams",
            "hypothesis-fuzzing",
            "mutation-plan",
            "e2e-a11y",
            "mutation-verification",
            "ci-success",
        ),
    ),
    WorkflowTestCase(
        name="push-ci-graph",
        workflow_file="ci.yml",
        event_name="push",
        event_payload={"ref": "refs/heads/main", "after": "c" * 40},
        expected_jobs=("changes", "quality-gate", "test-suite", "ci-success"),
    ),
    WorkflowTestCase(
        name="repository-dispatch-triggers-ci-finalize",
        workflow_file="ci-finalize.yml",
        event_name="repository_dispatch",
        event_payload={
            "action": "hexaqueue-run-completed",
            "client_payload": {
                "gh_run_id": "12345",
                "head_sha": "d" * 40,
                "hexaqueue_run_id": "run-1",
                "status": "COMPLETED",
            },
        },
        expected_jobs=("ci-success",),
    ),
]


@pytest.mark.parametrize("case", WORKFLOW_CASES, ids=lambda c: c.name)
def test_act_dry_run_job_graph(
    case: WorkflowTestCase, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Verify ``act -l`` schedules expected jobs for each WorkflowTestCase."""
    act_bin = _find_tool("act")
    if act_bin is None:
        pytest.skip("act is not installed")

    repo_root = _repo_root(request)
    event_file = tmp_path / f"{case.name}.json"
    event_file.write_text(json.dumps(case.event_payload), encoding="utf-8")

    res = subprocess.run(
        [
            act_bin,
            "-l",
            "-W",
            f".github/workflows/{case.workflow_file}",
            "-e",
            str(event_file),
            case.event_name,
        ],
        cwd=repo_root,
        env={**os.environ, "DOCKER_HOST": ""},
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"act -l failed:\n{res.stdout}\n{res.stderr}"

    scheduled_jobs: set[str] = set()
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit():
            scheduled_jobs.add(parts[1])

    for job_id in case.expected_jobs:
        assert job_id in scheduled_jobs, (
            f"Expected job {job_id!r} in {scheduled_jobs} for {case.name}"
        )


@dataclass(frozen=True)
class BlastRadiusScenario:
    """Declarative Tier-1 blast-radius scenario for ``ci.yml``.

    Args:
        name: Human-readable path type / scenario label.
        files_changed: Representative modified file paths.
        event_name: Triggering GitHub event (``pull_request`` or ``push``).
        labels: Active PR labels (e.g. ``ci:local-only``, ``ci:skip-mutation``).
        mutation_has_affected: Whether ``mutation-plan`` finds affected packages.
        async_ci: Whether ``vars.HEXAQUEUE_ASYNC_CI == 'true'``.
        expected_jobs: Exact set of ``ci.yml`` job IDs expected to run.
        expected_local_only: Whether ``cluster-probe`` forces ``local-only=true``.
        expected_ci_success_deferred: Whether ``ci-success`` defers status to ``ci-finalize.yml``.
    """

    name: str
    files_changed: tuple[str, ...]
    event_name: str = "pull_request"
    labels: tuple[str, ...] = ()
    mutation_has_affected: bool = False
    async_ci: bool = False
    expected_jobs: frozenset[str] = frozenset()
    expected_local_only: bool = False
    expected_ci_success_deferred: bool = False


def simulate_ci_blast_radius(
    ci_data: dict[str, Any],
    scenario: BlastRadiusScenario,
) -> tuple[set[str], bool, bool]:
    """Simulate ``ci.yml`` path filters, job ``if:`` conditions, and async deferral."""
    regexes = _extract_path_regexes(ci_data)
    iac = any(regexes["iac"].search(p) for p in scenario.files_changed)
    e2e = any(regexes["e2e"].search(p) for p in scenario.files_changed)
    diagrams = any(regexes["diagrams"].search(p) for p in scenario.files_changed)
    workflows = any(regexes["workflows"].search(p) for p in scenario.files_changed)

    is_pr = scenario.event_name == "pull_request"
    has_local_only = is_pr and "ci:local-only" in scenario.labels
    has_skip_mut = is_pr and "ci:skip-mutation" in scenario.labels
    has_sync = is_pr and "ci:sync" in scenario.labels
    has_async = is_pr and "ci:async" in scenario.labels

    jobs = ci_data["jobs"]
    assert "ci:local-only" in str(
        next(s for s in jobs["cluster-probe"]["steps"] if s.get("id") == "probe")[
            "with"
        ]["local-only"]
    )
    resolve_step = next(
        s for s in jobs["cluster-probe"]["steps"] if s.get("id") == "resolve_mode"
    )
    assert "ci:sync" in str(resolve_step["env"]["HAS_SYNC"])
    assert "ci:async" in str(resolve_step["env"]["HAS_ASYNC"])
    assert "ci:skip-mutation" in str(jobs["mutation-verification"]["if"])
    assert "github.event_name == 'pull_request'" in str(
        jobs["mutation-verification"]["if"]
    )
    verify_step = next(
        s
        for s in jobs["ci-success"]["steps"]
        if s.get("name") == "Verify All Upstream Jobs Succeeded or Skipped"
    )
    assert 'if [ "$CI_MODE" = "async" ] && [ "$CLUSTER_READY" = "true" ]' in str(
        verify_step["run"]
    )

    active: set[str] = {
        "changes",
        "quality-gate",
        "cluster-probe",
        "test-suite",
        "hypothesis-fuzzing",
        "mutation-plan",
        "ci-success",
    }
    if iac:
        active.add("iac-gate")
    if is_pr and diagrams:
        active.add("architecture-diagrams")
    if e2e:
        active.add("e2e-a11y")
    if workflows:
        active.add("ci-workflow-tests")
    if is_pr and not has_skip_mut and scenario.mutation_has_affected:
        active.add("mutation-verification")
    effective_async = False if has_sync else (True if has_async else scenario.async_ci)
    ci_success_deferred = effective_async and not has_local_only
    return active, has_local_only, ci_success_deferred


BLAST_RADIUS_SCENARIOS: tuple[BlastRadiusScenario, ...] = (
    BlastRadiusScenario(
        name="Docs only",
        files_changed=("docs/guides/github-action.md",),
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "hypothesis-fuzzing",
                "mutation-plan",
                "ci-success",
            }
        ),
    ),
    BlastRadiusScenario(
        name="Root config (pyproject.toml)",
        files_changed=("pyproject.toml",),
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "architecture-diagrams",
                "hypothesis-fuzzing",
                "mutation-plan",
                "e2e-a11y",
                "ci-success",
            }
        ),
    ),
    BlastRadiusScenario(
        name="Workflow (ci.yml)",
        files_changed=(".github/workflows/ci.yml",),
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "iac-gate",
                "cluster-probe",
                "test-suite",
                "architecture-diagrams",
                "hypothesis-fuzzing",
                "mutation-plan",
                "e2e-a11y",
                "ci-workflow-tests",
                "ci-success",
            }
        ),
    ),
    BlastRadiusScenario(
        name="IaC (deploy/tofu/oci/main.tf)",
        files_changed=("deploy/tofu/oci/main.tf",),
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "iac-gate",
                "cluster-probe",
                "test-suite",
                "hypothesis-fuzzing",
                "mutation-plan",
                "ci-success",
            }
        ),
    ),
    BlastRadiusScenario(
        name="Source (core/server/dashboard)",
        files_changed=(
            "packages/hexaqueue_dashboard/src/hexaqueue_dashboard/adapters/ui/jobs_table.py",
        ),
        mutation_has_affected=True,
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "architecture-diagrams",
                "hypothesis-fuzzing",
                "mutation-plan",
                "e2e-a11y",
                "mutation-verification",
                "ci-success",
            }
        ),
    ),
    BlastRadiusScenario(
        name="Source (cli/worker)",
        files_changed=("packages/hexaqueue_cli/src/hexaqueue_cli/commands/cluster.py",),
        mutation_has_affected=True,
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "architecture-diagrams",
                "hypothesis-fuzzing",
                "mutation-plan",
                "mutation-verification",
                "ci-success",
            }
        ),
    ),
    BlastRadiusScenario(
        name="Tests (e2e)",
        files_changed=("tests/e2e/test_dashboard_accessibility.py",),
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "hypothesis-fuzzing",
                "mutation-plan",
                "e2e-a11y",
                "ci-success",
            }
        ),
    ),
    BlastRadiusScenario(
        name="Tests (unit only)",
        files_changed=("packages/hexaqueue_cli/tests/unit/commands/test_workflow.py",),
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "hypothesis-fuzzing",
                "mutation-plan",
                "ci-success",
            }
        ),
    ),
    BlastRadiusScenario(
        name="PR + ci:local-only",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        labels=("ci:local-only",),
        mutation_has_affected=True,
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "architecture-diagrams",
                "hypothesis-fuzzing",
                "mutation-plan",
                "e2e-a11y",
                "mutation-verification",
                "ci-success",
            }
        ),
        expected_local_only=True,
    ),
    BlastRadiusScenario(
        name="PR + ci:skip-mutation",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        labels=("ci:skip-mutation",),
        mutation_has_affected=True,
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "architecture-diagrams",
                "hypothesis-fuzzing",
                "mutation-plan",
                "e2e-a11y",
                "ci-success",
            }
        ),
    ),
    BlastRadiusScenario(
        name="Push to main",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        event_name="push",
        mutation_has_affected=True,
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "hypothesis-fuzzing",
                "mutation-plan",
                "e2e-a11y",
                "ci-success",
            }
        ),
    ),
    BlastRadiusScenario(
        name="PR + async CI",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        mutation_has_affected=True,
        async_ci=True,
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "architecture-diagrams",
                "hypothesis-fuzzing",
                "mutation-plan",
                "e2e-a11y",
                "mutation-verification",
                "ci-success",
            }
        ),
        expected_ci_success_deferred=True,
    ),
    BlastRadiusScenario(
        name="PR + async CI + ci:local-only",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        labels=("ci:local-only",),
        mutation_has_affected=True,
        async_ci=True,
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "architecture-diagrams",
                "hypothesis-fuzzing",
                "mutation-plan",
                "e2e-a11y",
                "mutation-verification",
                "ci-success",
            }
        ),
        expected_local_only=True,
        expected_ci_success_deferred=False,
    ),
    BlastRadiusScenario(
        name="PR + ci:sync (overrides async)",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        labels=("ci:sync",),
        mutation_has_affected=True,
        async_ci=True,
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "architecture-diagrams",
                "hypothesis-fuzzing",
                "mutation-plan",
                "e2e-a11y",
                "mutation-verification",
                "ci-success",
            }
        ),
        expected_ci_success_deferred=False,
    ),
    BlastRadiusScenario(
        name="PR + ci:async (overrides sync)",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        labels=("ci:async",),
        mutation_has_affected=True,
        async_ci=False,
        expected_jobs=frozenset(
            {
                "changes",
                "quality-gate",
                "cluster-probe",
                "test-suite",
                "architecture-diagrams",
                "hypothesis-fuzzing",
                "mutation-plan",
                "e2e-a11y",
                "mutation-verification",
                "ci-success",
            }
        ),
        expected_ci_success_deferred=True,
    ),
)


@pytest.mark.parametrize("scenario", BLAST_RADIUS_SCENARIOS, ids=lambda s: s.name)
def test_ci_blast_radius_scenarios(
    scenario: BlastRadiusScenario, request: pytest.FixtureRequest
) -> None:
    """Verify Tier-1 blast-radius simulation matches expected CI jobs."""
    ci_data = _load_ci_yaml(_repo_root(request))
    jobs, local_only, ci_success_deferred = simulate_ci_blast_radius(ci_data, scenario)
    assert jobs == set(scenario.expected_jobs)
    assert local_only is scenario.expected_local_only
    assert ci_success_deferred is scenario.expected_ci_success_deferred
