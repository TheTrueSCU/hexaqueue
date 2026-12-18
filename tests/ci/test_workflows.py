"""WorkflowTestCase suite for ``ci.yml``, ``ci-finalize.yml``, and ``action.yml``.

Notes/Architectural Intent:
    Implements ``hexaqueue#257`` by combining ``actionlint``, ``wrkflw``, and
    ``act -l`` workflow graph checks with deterministic path-filter and
    label-override assertions for ``ci:local-only``, ``ci:skip-mutation``,
    ``push`` vs ``pull_request``, and ``repository_dispatch``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from hexaqual.adapters.runners.workflows_runner import (
    evaluate_workflow_cases,
    extract_path_filter_regexes,
    find_workflow_tool,
    run_actionlint,
    run_wrkflw_validate,
)
from hexaqual.domain.workflows import BlastRadiusScenario, WorkflowTestCase


def _repo_root(request: pytest.FixtureRequest) -> Path:
    return Path(request.config.rootpath)


def _load_ci_yaml(repo_root: Path) -> dict[str, Any]:
    ci_path = repo_root / ".github" / "workflows" / "ci.yml"
    return yaml.safe_load(ci_path.read_text(encoding="utf-8"))


def test_actionlint_passes_all_workflows(request: pytest.FixtureRequest) -> None:
    """Verify ``actionlint`` passes with zero errors on all workflows."""
    if find_workflow_tool("actionlint") is None:
        pytest.skip("actionlint is not installed")
    res = run_actionlint(_repo_root(request))
    assert res.returncode == 0, f"actionlint failed:\n{res.stdout}\n{res.stderr}"


def test_wrkflw_validates_all_workflows(request: pytest.FixtureRequest) -> None:
    """Verify ``wrkflw validate`` accepts every workflow in ``.github/workflows/``."""
    if find_workflow_tool("wrkflw") is None:
        pytest.skip("wrkflw is not installed")
    res = run_wrkflw_validate(_repo_root(request))
    assert res.returncode == 0, f"wrkflw validate failed:\n{res.stdout}\n{res.stderr}"


WORKFLOW_CASES: tuple[WorkflowTestCase, ...] = (
    WorkflowTestCase(
        name="pr-ci-graph",
        workflow_file="ci.yml",
        event_name="pull_request",
        expected_jobs_run=(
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
        expected_jobs_run=("changes", "quality-gate", "test-suite", "ci-success"),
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
        expected_jobs_run=("ci-success",),
    ),
)


def test_act_dry_run_job_graph(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """Verify ``act -l`` schedules expected jobs for each WorkflowTestCase."""
    if find_workflow_tool("act") is None:
        pytest.skip("act is not installed")
    failures = evaluate_workflow_cases(_repo_root(request), WORKFLOW_CASES, tmp_path)
    assert failures == [], "\n".join(failures)


def simulate_ci_blast_radius(
    ci_data: dict[str, Any],
    scenario: BlastRadiusScenario,
) -> tuple[set[str], bool, bool]:
    """Simulate ``ci.yml`` path filters, job ``if:`` conditions, and async deferral."""
    regexes = extract_path_filter_regexes(ci_data)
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
    probe_with = next(
        s for s in jobs["cluster-probe"]["steps"] if s.get("id") == "probe"
    )["with"]
    assert "ci:local-only" in str(probe_with["local-only"])
    assert probe_with["mode"] == "auto"
    assert "HEXAQUEUE_ASYNC_CI" in str(probe_with["async-ci"])
    assert "ci:skip-mutation" in str(jobs["mutation-verification"]["if"])
    assert "github.event_name == 'pull_request'" in str(
        jobs["mutation-verification"]["if"]
    )
    verify_step = next(
        s
        for s in jobs["ci-success"]["steps"]
        if s.get("name") == "Verify All Upstream Jobs Succeeded or Skipped"
    )
    assert (
        'if [ "$CI_MODE" = "async" ] && [ "$CLUSTER_READY" = "true" ] && [ "$MUTATION_RESULT" = "success" ]'
        in str(verify_step["run"])
    )
    assert "commits/${HEAD_SHA}/status" in str(verify_step["run"])
    assert (
        'if [ "$current_ci_status" = "success" ] || [ "$current_ci_status" = "failure" ]'
        in str(verify_step["run"])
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
    ci_success_deferred = (
        effective_async
        and not has_local_only
        and is_pr
        and not has_skip_mut
        and scenario.mutation_has_affected
    )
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


def test_negative_blast_radius_scenarios(request: pytest.FixtureRequest) -> None:
    """Verify negative BlastRadiusScenario expectations catch misconfigured gating."""
    ci_data = _load_ci_yaml(_repo_root(request))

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

    skip_mut = BlastRadiusScenario(
        name="negative-skip-mutation",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        labels=("ci:skip-mutation",),
        mutation_has_affected=True,
    )
    skip_jobs, _, _ = simulate_ci_blast_radius(ci_data, skip_mut)
    assert "mutation-verification" not in skip_jobs

    push_main = BlastRadiusScenario(
        name="negative-push-main",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        event_name="push",
        mutation_has_affected=True,
    )
    push_jobs, _, _ = simulate_ci_blast_radius(ci_data, push_main)
    assert "mutation-verification" not in push_jobs
    assert "architecture-diagrams" not in push_jobs

    async_local = BlastRadiusScenario(
        name="negative-async-local-only",
        files_changed=("packages/hexaqueue_core/src/hexaqueue_core/domain/job.py",),
        labels=("ci:local-only",),
        async_ci=True,
    )
    _, async_local_flag, async_deferred = simulate_ci_blast_radius(ci_data, async_local)
    assert async_local_flag is True
    assert async_deferred is False


def test_cluster_probe_exposes_attempt_and_rerun_steps(
    request: pytest.FixtureRequest,
) -> None:
    """Verify cluster-probe exposes attempt and downstream jobs handle failed-only reruns."""
    root = _repo_root(request)
    probe_action = yaml.safe_load(
        (root / ".github" / "actions" / "cluster-probe" / "action.yml").read_text(
            encoding="utf-8"
        )
    )
    assert "attempt" in probe_action["outputs"]

    for wf_name, job_names in (
        ("ci.yml", ("test-suite", "hypothesis-fuzzing", "mutation-verification")),
        ("fuzz.yml", ("fuzz",)),
        ("mutation_scheduled.yml", ("mutation-audit",)),
    ):
        wf_data = yaml.safe_load(
            (root / ".github" / "workflows" / wf_name).read_text(encoding="utf-8")
        )
        probe_outputs = wf_data["jobs"]["cluster-probe"]["outputs"]
        assert "attempt" in probe_outputs, (
            f"{wf_name} missing cluster-probe.outputs.attempt"
        )

        for job_name in job_names:
            steps = wf_data["jobs"][job_name]["steps"]
            rerun_steps = [s for s in steps if s.get("id") == "rerun"]
            assert len(rerun_steps) == 1, f"{wf_name}:{job_name} missing rerun step"
            cond = str(rerun_steps[0].get("if", ""))
            with_cfg = rerun_steps[0].get("with", {})
            assert "github.run_attempt > 1" in cond
            assert with_cfg.get("role") == "rerun"
            assert "needs.cluster-probe.outputs.attempt" in str(
                with_cfg.get("probe-attempt", "")
            )
