"""CLI commands for declarative Hexaqueue-as-Code stack planning (#182 phase 0).

Notes/Architectural Intent:
    Implements ``hq topology plan`` over the pure domain model in
    ``hexaqueue_core.domain.topology``. Validates topology manifests, computes
    optional structural diffs against a base manifest, emits OpenTofu variable
    files (``.tfvars`` / ``.tfvars.json``), and renders accessible multi-CSP
    diagrams in SVG, PNG (via optional ``diagrams``/Graphviz), or Mermaid format.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer
import yaml
from rich.console import Console
from rich.table import Table

from hexaqueue_cli.commands import topology_image
from hexaqueue_core.adapters.topology import render_topology_diagram
from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology import (
    TopologyComparisonMatrix,
    TopologyDiff,
    TopologyDriftReport,
    TopologyManifest,
    assess_capacity_drift,
    compare_stack_and_live,
    diff_topologies,
    infer_topology,
    redact_topology_manifest,
    render_tofu_tfvars,
    render_tofu_tfvars_hcl,
    render_topology_mermaid,
    render_topology_svg,
    validate_topology,
)

app = typer.Typer(
    name="topology",
    help="Validate, diff, and plan declarative multi-CSP Hexaqueue topologies.",
    no_args_is_help=True,
)
app.add_typer(topology_image.app, name="image")
console = Console()


def _load_manifest(path: Path) -> TopologyManifest:
    """Load and parse a YAML or JSON topology manifest file.

    Args:
        path: Path to the topology manifest file.

    Returns:
        Validated Pydantic ``TopologyManifest`` instance.

    Raises:
        typer.Exit: If file contents cannot be parsed into a mapping.
    """
    raw_text = path.read_text(encoding="utf-8")
    payload = yaml.safe_load(raw_text)
    if not isinstance(payload, dict):
        console.print(
            f"[red]Error:[/red] Manifest '{path}' must be a YAML/JSON mapping."
        )
        raise typer.Exit(code=1)
    return TopologyManifest.model_validate(payload)


def _print_plan_table(
    manifest: TopologyManifest,
    diff: TopologyDiff | None,
) -> None:
    """Render a Rich summary table for the validated topology and optional diff."""
    table = Table(title=f"Stack Plan: {manifest.name}")
    table.add_column("Node ID", style="cyan")
    table.add_column("Kind")
    table.add_column("Provider")
    table.add_column("Region / Zone")
    if diff is not None:
        table.add_column("Change")
        for nd in diff.nodes:
            node = nd.after or nd.before
            if node is None:
                continue
            loc = "/".join(p for p in (node.region, node.zone) if p) or "-"
            change_txt = nd.kind.value
            if nd.changed_fields:
                change_txt = f"{change_txt} ({', '.join(nd.changed_fields)})"
            table.add_row(
                node.id, node.kind.value, node.provider.value, loc, change_txt
            )
    else:
        for node in sorted(manifest.nodes, key=lambda n: n.id):
            loc = "/".join(p for p in (node.region, node.zone) if p) or "-"
            table.add_row(node.id, node.kind.value, node.provider.value, loc)
    console.print(table)


def _print_drift_table(title: str, report: TopologyDriftReport) -> None:
    """Render a Rich table showing per-provider live count vs envelope bounds."""
    table = Table(title=title)
    table.add_column("Provider", style="cyan")
    table.add_column("Live")
    table.add_column("Min")
    table.add_column("Max")
    table.add_column("Status")
    table.add_column("Drain")
    for pool in report.pools:
        max_txt = str(pool.max_nodes) if pool.max_nodes is not None else "unbounded"
        table.add_row(
            pool.provider.value,
            str(pool.live_nodes),
            str(pool.min_nodes),
            max_txt,
            pool.status.value,
            str(pool.disruptive_drain),
        )
    console.print(table)


def _write_tfvars_output(
    tfvars_out: Path,
    manifest: TopologyManifest,
    provider: CspProvider | None,
) -> None:
    """Write ``.tfvars`` (HCL) or ``.tfvars.json`` output."""
    tfvars_out.parent.mkdir(parents=True, exist_ok=True)
    if tfvars_out.suffix == ".tfvars":
        tfvars_out.write_text(
            render_tofu_tfvars_hcl(manifest, provider=provider),
            encoding="utf-8",
        )
        return
    data = render_tofu_tfvars(manifest, provider=provider)
    tfvars_out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _compute_live_comparison(
    manifest: TopologyManifest,
    base_manifest: TopologyManifest | None,
    live_path: Path | None,
) -> tuple[TopologyDriftReport | None, TopologyComparisonMatrix | None]:
    """Compute envelope drift/impact report and optional 3-way matrix."""
    if live_path is None:
        return None, None
    live_manifest = _load_manifest(live_path)
    if base_manifest is not None:
        matrix = compare_stack_and_live(base_manifest, manifest, live_manifest)
        return matrix.proposed_impact, matrix
    return assess_capacity_drift(manifest, live_manifest, mode="impact"), None


def _write_diagram_output(
    diagram: Path,
    manifest: TopologyManifest,
    diff: TopologyDiff | None,
    mermaid_text: str,
) -> None:
    """Write the requested diagram artifact (``.mmd``, ``.png``, or ``.svg``)."""
    diagram.parent.mkdir(parents=True, exist_ok=True)
    suffix = diagram.suffix.lower()
    if suffix in (".mmd", ".mermaid"):
        diagram.write_text(mermaid_text + "\n", encoding="utf-8")
        return
    if suffix == ".png":
        rendered_png = render_topology_diagram(
            manifest, diff=diff, outformat="png", output_path=diagram
        )
        if rendered_png is None:
            console.print(
                "[red]Error:[/red] PNG rendering requires optional 'diagrams' and Graphviz."
            )
            raise typer.Exit(code=1)
        return
    rendered_svg = render_topology_diagram(
        manifest, diff=diff, outformat="svg", output_path=diagram
    )
    if rendered_svg is None:
        diagram.write_text(render_topology_svg(manifest, diff=diff), encoding="utf-8")


@app.command("plan")
def plan_cmd(
    manifest_path: Path = typer.Argument(
        ...,
        help="Path to declarative stack topology manifest (YAML or JSON).",
        exists=True,
        readable=True,
    ),
    diff_base: Path | None = typer.Option(
        None,
        "--diff",
        help="Baseline topology manifest to diff against.",
        exists=True,
        readable=True,
    ),
    live_path: Path | None = typer.Option(
        None,
        "--live",
        help="Observed live topology manifest for envelope drift/impact checks.",
        exists=True,
        readable=True,
    ),
    redact: bool = typer.Option(
        False,
        "--redact",
        help="Replace concrete CSP names/IDs/ports with role aliases in diagrams.",
    ),
    provider: CspProvider | None = typer.Option(
        None,
        "--provider",
        help="Optional CSP filter when rendering OpenTofu variables.",
    ),
    tfvars_out: Path | None = typer.Option(
        None,
        "--tfvars-out",
        help="Write OpenTofu variables to a .tfvars or .tfvars.json file.",
    ),
    diagram: Path | None = typer.Option(
        None,
        "--diagram",
        help="Write topology diagram (extension controls format: .svg, .png, .mmd).",
    ),
    mermaid_out: Path | None = typer.Option(
        None,
        "--mermaid-out",
        help="Write Mermaid flowchart diff source to a file.",
    ),
    output_format: str = typer.Option(
        "table",
        "--format",
        help="Output format: table or json.",
    ),
) -> None:
    """Validate a stack manifest, compute diffs, and render tfvars/diagrams.

    Args:
        manifest_path: Target topology manifest YAML/JSON path.
        diff_base: Optional baseline manifest path for diffing.
        live_path: Optional observed live topology manifest for drift/impact checks.
        redact: Replace concrete CSP names, IDs, and ports with role aliases.
        provider: Optional CSP filter for rendered OpenTofu variables.
        tfvars_out: Optional output path for `.tfvars` or `.tfvars.json`.
        diagram: Optional output path for SVG, PNG, or Mermaid diagram.
        mermaid_out: Optional output path for Mermaid diff source.
        output_format: Console output format (``table`` or ``json``).

    Raises:
        typer.Exit: With exit code 1 if manifest validation fails or PNG
            rendering is requested without Graphviz/``diagrams``.
    """
    manifest = infer_topology(_load_manifest(manifest_path))
    errors = validate_topology(manifest)
    if errors:
        for err in errors:
            console.print(f"[red]Validation error:[/red] {err}")
        raise typer.Exit(code=1)

    base_manifest = (
        infer_topology(_load_manifest(diff_base)) if diff_base is not None else None
    )
    diff = diff_topologies(base_manifest, manifest) if base_manifest else None
    impact, matrix = _compute_live_comparison(manifest, base_manifest, live_path)

    if tfvars_out is not None:
        _write_tfvars_output(tfvars_out, manifest, provider)

    render_manifest = (
        redact_topology_manifest(manifest, allow_csp_details=False)
        if redact
        else manifest
    )
    render_diff = (
        diff_topologies(
            redact_topology_manifest(base_manifest, allow_csp_details=False),
            render_manifest,
        )
        if redact and base_manifest is not None
        else diff
    )
    mermaid_text = render_topology_mermaid(render_manifest, diff=render_diff)
    if mermaid_out is not None:
        mermaid_out.parent.mkdir(parents=True, exist_ok=True)
        mermaid_out.write_text(mermaid_text + "\n", encoding="utf-8")

    if diagram is not None:
        _write_diagram_output(diagram, render_manifest, render_diff, mermaid_text)

    if output_format.lower() == "json":
        summary: dict[str, Any] = {
            "name": manifest.name,
            "providers": [p.value for p in manifest.providers()],
            "node_count": len(manifest.nodes),
            "edge_count": len(manifest.edges),
            "valid": True,
            "redacted": redact,
            "diff": diff.model_dump() if diff is not None else None,
            "impact": impact.model_dump() if impact is not None else None,
            "comparison": matrix.model_dump() if matrix is not None else None,
        }
        console.print(json.dumps(summary, indent=2))
        return

    _print_plan_table(render_manifest, render_diff)
    if diff is not None:
        implied_suffix = (
            f", [i]{diff.implied_count} implied" if diff.implied_count else ""
        )
        console.print(
            f"Summary: +{diff.added_count} added, ~{diff.modified_count} modified, "
            f"-{diff.removed_count} removed{implied_suffix}"
        )
    if matrix is not None:
        _print_drift_table("Deployed Drift (live vs deployed)", matrix.deployed_drift)
        _print_drift_table("Apply Impact (live vs proposed)", matrix.proposed_impact)
    elif impact is not None:
        _print_drift_table("Apply Impact (live vs proposed)", impact)


__all__ = [
    "app",
    "plan_cmd",
]
