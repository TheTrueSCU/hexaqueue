"""Run local GitHub Actions validation pyramid (logic, lint, graph, deep).

Notes/Architectural Intent:
    Provides a single-command runner for ``hexaqueue#257`` with a unified
    ``--tier`` selector supporting one or more tiers (``logic``, ``lint``,
    ``graph``, ``deep``, ``all``) and printing the CI Blast-Radius Matrix.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from hexaqual.adapters.workspace import get_repo_root
from rich.console import Console
from rich.table import Table

GRID_JOBS: tuple[tuple[str, str], ...] = (
    ("quality-gate", "Lint"),
    ("iac-gate", "IaC"),
    ("test-suite", "Tests"),
    ("architecture-diagrams", "Diagrams"),
    ("hypothesis-fuzzing", "Fuzz"),
    ("e2e-a11y", "E2E"),
    ("mutation-verification", "Mutate"),
    ("ci-success", "Gate"),
)
TIER_ORDER: tuple[str, ...] = ("logic", "lint", "graph", "deep")


def _resolve_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    shim = Path.home() / ".local" / "share" / "mise" / "shims" / name
    return str(shim) if shim.is_file() else None


def _print_blast_radius_grid(repo_root: Path) -> None:
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from tests.ci.test_workflows import (
        BLAST_RADIUS_SCENARIOS,
        _load_ci_yaml,
        simulate_ci_blast_radius,
    )

    ci_data = _load_ci_yaml(repo_root)
    table = Table(title="CI Blast-Radius Matrix (Path Type × Jobs Run)")
    table.add_column("Path Type / Scenario", style="bold cyan", no_wrap=True)
    for _job_id, short_label in GRID_JOBS:
        table.add_column(short_label, justify="center")
    table.add_column("Mode", justify="center")

    for scenario in BLAST_RADIUS_SCENARIOS:
        active_jobs, local_only, _deferred = simulate_ci_blast_radius(ci_data, scenario)
        cells = [
            "[green]✓[/green]" if job_id in active_jobs else "[dim]—[/dim]"
            for job_id, _ in GRID_JOBS
        ]
        mode_cell = "[yellow]local[/yellow]" if local_only else "auto"
        table.add_row(scenario.name, *cells, mode_cell)

    Console(width=120).print(table)


def _run_step(label: str, cmd: list[str], cwd: Path) -> int:
    sys.stdout.write(f"\n==> {label}: {' '.join(cmd)}\n")
    sys.stdout.flush()
    res = subprocess.run(cmd, cwd=cwd, check=False)
    return res.returncode


def _expand_tiers(raw_tiers: list[str] | None) -> list[str]:
    if not raw_tiers:
        return ["logic", "lint", "graph"]
    requested: set[str] = set()
    for item in raw_tiers:
        for part in item.split(","):
            name = part.strip().lower()
            if name == "all":
                requested.update(TIER_ORDER)
            elif name in TIER_ORDER:
                requested.add(name)
            else:
                msg = f"Unknown tier {name!r}; choose from {', '.join((*TIER_ORDER, 'all'))}."
                raise ValueError(msg)
    return [t for t in TIER_ORDER if t in requested]


def _run_tier(tier: str, repo_root: Path) -> int:
    if tier == "logic":
        _print_blast_radius_grid(repo_root)
        return _run_step(
            "Tier 1 (logic): pytest blast_radius",
            [
                sys.executable,
                "-m",
                "pytest",
                "tests/ci/test_workflows.py",
                "-k",
                "blast_radius",
                "-n",
                "0",
                "-v",
            ],
            repo_root,
        )

    if tier == "lint":
        actionlint_bin = _resolve_tool("actionlint")
        if actionlint_bin is None:
            sys.stdout.write(
                "\n==> Tier 2 (lint): actionlint not installed; skipping.\n"
            )
            return 0
        return _run_step("Tier 2 (lint): actionlint", [actionlint_bin], repo_root)

    if tier == "graph":
        wrkflw_bin = _resolve_tool("wrkflw")
        if wrkflw_bin is not None:
            rc = _run_step(
                "Tier 3 (graph): wrkflw validate", [wrkflw_bin, "validate"], repo_root
            )
            if rc != 0:
                return rc
        return _run_step(
            "Tier 3 (graph): pytest tests/github & tests/ci",
            [
                sys.executable,
                "-m",
                "pytest",
                "tests/github",
                "tests/ci",
                "-k",
                "not blast_radius",
                "-n",
                "0",
                "-v",
            ],
            repo_root,
        )

    # tier == "deep"
    has_docker = Path("/var/run/docker.sock").exists() or bool(
        os.environ.get("DOCKER_HOST")
    )
    if has_docker:
        act_bin = _resolve_tool("act")
        if act_bin is None:
            sys.stdout.write("\n==> Tier 4 (deep): act not installed; skipping.\n")
            return 0
        return _run_step(
            "Tier 4 (deep): act -n ci-finalize.yml",
            [
                act_bin,
                "-P",
                "ubuntu-latest=catthehacker/ubuntu:act-latest",
                "-n",
                "-W",
                ".github/workflows/ci-finalize.yml",
                "repository_dispatch",
            ],
            repo_root,
        )

    wrkflw_bin = _resolve_tool("wrkflw")
    if wrkflw_bin is None:
        sys.stdout.write(
            "\n==> Tier 4 (deep): neither Docker nor wrkflw available; skipping.\n"
        )
        return 0
    return _run_step(
        "Tier 4 (deep): wrkflw emulation action_ci.yml",
        [
            wrkflw_bin,
            "run",
            "--runtime",
            "emulation",
            ".github/workflows/action_ci.yml",
            "--job",
            "action-local-only",
        ],
        repo_root,
    )


def main(argv: list[str] | None = None) -> int:
    """Execute one or more CI validation tiers."""
    parser = argparse.ArgumentParser(
        description="Run local CI validation pyramid tiers."
    )
    parser.add_argument(
        "--tier",
        nargs="+",
        default=None,
        help="One or more tiers to run: logic, lint, graph, deep, all (default: logic lint graph).",
    )
    args = parser.parse_args(argv)

    repo_root = get_repo_root()
    tiers = _expand_tiers(args.tier)
    for tier in tiers:
        rc = _run_tier(tier, repo_root)
        if rc != 0:
            return rc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
