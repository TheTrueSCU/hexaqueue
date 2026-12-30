"""CLI commands for declarative Hexaqueue-as-Code stack planning (#182 phase 0).

Notes/Architectural Intent:
    Implements ``hq stack plan`` over the pure domain model in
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

from hexaqueue_core.adapters.topology import render_topology_diagram
from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology import (
    TopologyDiff,
    TopologyManifest,
    diff_topologies,
    render_tofu_tfvars,
    render_tofu_tfvars_hcl,
    render_topology_mermaid,
    render_topology_svg,
    validate_topology,
)

app = typer.Typer(
    name="stack",
    help="Validate, diff, and plan declarative multi-CSP Hexaqueue stacks.",
    no_args_is_help=True,
)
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
        provider: Optional CSP filter for rendered OpenTofu variables.
        tfvars_out: Optional output path for `.tfvars` or `.tfvars.json`.
        diagram: Optional output path for SVG, PNG, or Mermaid diagram.
        mermaid_out: Optional output path for Mermaid diff source.
        output_format: Console output format (``table`` or ``json``).

    Raises:
        typer.Exit: With exit code 1 if manifest validation fails or PNG
            rendering is requested without Graphviz/``diagrams``.
    """
    manifest = _load_manifest(manifest_path)
    errors = validate_topology(manifest)
    if errors:
        for err in errors:
            console.print(f"[red]Validation error:[/red] {err}")
        raise typer.Exit(code=1)

    diff: TopologyDiff | None = None
    if diff_base is not None:
        base_manifest = _load_manifest(diff_base)
        diff = diff_topologies(base_manifest, manifest)

    if tfvars_out is not None:
        tfvars_out.parent.mkdir(parents=True, exist_ok=True)
        if tfvars_out.suffix == ".tfvars":
            tfvars_out.write_text(
                render_tofu_tfvars_hcl(manifest, provider=provider),
                encoding="utf-8",
            )
        else:
            data = render_tofu_tfvars(manifest, provider=provider)
            tfvars_out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    mermaid_text = render_topology_mermaid(manifest, diff=diff)
    if mermaid_out is not None:
        mermaid_out.parent.mkdir(parents=True, exist_ok=True)
        mermaid_out.write_text(mermaid_text + "\n", encoding="utf-8")

    if diagram is not None:
        _write_diagram_output(diagram, manifest, diff, mermaid_text)

    if output_format.lower() == "json":
        summary: dict[str, Any] = {
            "name": manifest.name,
            "providers": [p.value for p in manifest.providers()],
            "node_count": len(manifest.nodes),
            "edge_count": len(manifest.edges),
            "valid": True,
            "diff": diff.model_dump() if diff is not None else None,
        }
        console.print(json.dumps(summary, indent=2))
    else:
        _print_plan_table(manifest, diff)
        if diff is not None:
            console.print(
                f"Summary: +{diff.added_count} added, ~{diff.modified_count} modified, "
                f"-{diff.removed_count} removed"
            )


__all__ = [
    "app",
    "plan_cmd",
]
