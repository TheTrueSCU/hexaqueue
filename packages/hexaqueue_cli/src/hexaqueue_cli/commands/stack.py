"""CLI commands for declarative Hexaqueue-as-Code stack planning (#182 phase 0).

Notes/Architectural Intent:
    Implements ``hq stack plan`` over the pure domain model in
    ``hexaqueue_core.domain.topology``. Validates topology manifests, computes
    optional structural diffs against a base manifest, emits OpenTofu variable
    files (``.tfvars`` / ``.tfvars.json``), and renders accessible multi-CSP
    diagrams in SVG, PNG (via optional ``diagrams``/Graphviz), or Mermaid format.
"""

from __future__ import annotations

import html
import json
import tempfile
from pathlib import Path
from typing import Any

import typer
import yaml
from rich.console import Console
from rich.table import Table

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology import (
    TopologyChangeKind,
    TopologyDiff,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
    diff_topologies,
    render_tofu_tfvars,
    render_tofu_tfvars_hcl,
    render_topology_mermaid,
    validate_topology,
)
from hexaqueue_core.utils.imports import optional_dependency

app = typer.Typer(
    name="stack",
    help="Validate, diff, and plan declarative multi-CSP Hexaqueue stacks.",
    no_args_is_help=True,
)
console = Console()

_DIFF_FILL_STROKE: dict[TopologyChangeKind, tuple[str, str, str]] = {
    TopologyChangeKind.ADDED: ("#dcfce7", "#16a34a", "#14532d"),
    TopologyChangeKind.MODIFIED: ("#fef3c7", "#d97706", "#78350f"),
    TopologyChangeKind.REMOVED: ("#fee2e2", "#dc2626", "#7f1d1d"),
    TopologyChangeKind.UNCHANGED: ("#f1f5f9", "#475569", "#0f172a"),
}

_PROVIDER_BOX_COLORS: dict[str, str] = {
    "OCI": "#0ea5e9",
    "GCP": "#3b82f6",
    "AWS": "#f59e0b",
    "AZURE": "#6366f1",
    "LOCAL": "#64748b",
    "ONPREM": "#64748b",
}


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


_DIFF_BADGES: dict[TopologyChangeKind, str] = {
    TopologyChangeKind.ADDED: " [+]",
    TopologyChangeKind.MODIFIED: " [~]",
    TopologyChangeKind.REMOVED: " [-]",
    TopologyChangeKind.UNCHANGED: "",
}

_DIFF_EDGE_COLORS: dict[TopologyChangeKind, str] = {
    TopologyChangeKind.ADDED: "#16a34a",
    TopologyChangeKind.MODIFIED: "#d97706",
    TopologyChangeKind.REMOVED: "#dc2626",
    TopologyChangeKind.UNCHANGED: "#64748b",
}


def _collect_diff_nodes(
    manifest: TopologyManifest,
    diff: TopologyDiff | None,
) -> tuple[dict[str, TopologyChangeKind], dict[str, list[TopologyNode]]]:
    """Group manifest + removed nodes by CSP and return node diff statuses."""
    node_status: dict[str, TopologyChangeKind] = {}
    removed_nodes: list[TopologyNode] = []
    if diff is not None:
        for nd in diff.nodes:
            node_status[nd.id] = nd.kind
            if nd.kind == TopologyChangeKind.REMOVED and nd.before is not None:
                removed_nodes.append(nd.before)
    by_provider: dict[str, list[TopologyNode]] = {}
    for node in [*manifest.nodes, *removed_nodes]:
        by_provider.setdefault(node.provider.value, []).append(node)
    return node_status, by_provider


def _render_svg_edges(
    edges: list[TopologyEdge],
    diff: TopologyDiff | None,
    centers: dict[str, tuple[int, int]],
) -> str:
    """Render SVG ``<line>`` elements for manifest and removed edges."""
    edge_status: dict[tuple[str, str], TopologyChangeKind] = {}
    removed_edges: list[TopologyEdge] = []
    if diff is not None:
        for ed in diff.edges:
            edge_status[(ed.source, ed.target)] = ed.kind
            if ed.kind == TopologyChangeKind.REMOVED and ed.before is not None:
                removed_edges.append(ed.before)

    edge_svg: list[str] = []
    for edge in [*edges, *removed_edges]:
        if edge.source not in centers or edge.target not in centers:
            continue
        x1, y1 = centers[edge.source]
        x2, y2 = centers[edge.target]
        status = edge_status.get(
            (edge.source, edge.target), TopologyChangeKind.UNCHANGED
        )
        color = _DIFF_EDGE_COLORS[status]
        dash = ' stroke-dasharray="5 3"' if status == TopologyChangeKind.REMOVED else ""
        edge_svg.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
            f'stroke="{color}" stroke-width="2"{dash}/>'
        )
    return "".join(edge_svg)


def _render_diff_svg(
    manifest: TopologyManifest,
    diff: TopologyDiff | None = None,
) -> str:
    """Render a self-contained accessible SVG grouped by CSP with diff colors.

    Args:
        manifest: Target ``TopologyManifest`` to render.
        diff: Optional ``TopologyDiff`` highlighting added/modified/removed items.

    Returns:
        Inline SVG markup string with ``<title>``, ``aria-label``, per-CSP
        bounding boxes, and color-coded diff edges.
    """
    node_status, by_provider = _collect_diff_nodes(manifest, diff)
    providers = sorted(by_provider)
    box_w, box_gap, pad_x, pad_y, row_h = 240, 40, 24, 54, 56
    max_rows = max((len(v) for v in by_provider.values()), default=1)
    width = max(
        480,
        pad_x * 2 + len(providers) * box_w + max(0, len(providers) - 1) * box_gap,
    )
    height = max(200, pad_y + 44 + max_rows * row_h + 44)

    centers: dict[str, tuple[int, int]] = {}
    group_svg: list[str] = []
    for col, prov in enumerate(providers):
        nodes = sorted(by_provider[prov], key=lambda n: n.id)
        bx = pad_x + col * (box_w + box_gap)
        bh = 44 + len(nodes) * row_h
        border = _PROVIDER_BOX_COLORS.get(prov, "#475569")
        region = next((n.region for n in nodes if n.region), "")
        box_title = f"{prov} {region}".strip()
        group_svg.append(
            f'<rect x="{bx}" y="{pad_y}" width="{box_w}" height="{bh}" rx="10" '
            f'fill="#ffffff" stroke="{border}" stroke-width="2"/>'
            f'<text x="{bx + 12}" y="{pad_y + 22}" fill="{border}" '
            f'font-family="sans-serif" font-size="13" font-weight="700">'
            f"{html.escape(box_title)}</text>"
        )
        for idx, node in enumerate(nodes):
            nx, ny, nw, nh = bx + 14, pad_y + 34 + idx * row_h, box_w - 28, 42
            status = node_status.get(node.id, TopologyChangeKind.UNCHANGED)
            fill, stroke, text_color = _DIFF_FILL_STROKE[status]
            dash = (
                ' stroke-dasharray="5 3"'
                if status == TopologyChangeKind.REMOVED
                else ""
            )
            label = f"{node.display_label()} ({node.kind.value}){_DIFF_BADGES[status]}"
            centers[node.id] = (nx + nw // 2, ny + nh // 2)
            group_svg.append(
                f'<rect x="{nx}" y="{ny}" width="{nw}" height="{nh}" rx="6" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1.5"{dash}/>'
                f'<text x="{nx + nw // 2}" y="{ny + 25}" text-anchor="middle" '
                f'fill="{text_color}" font-family="sans-serif" font-size="11">'
                f"{html.escape(label)}</text>"
            )

    edges_markup = _render_svg_edges(manifest.edges, diff, centers)
    title = f"Hexaqueue Stack Plan: {manifest.name} ({', '.join(providers)})"
    legend = (
        f'<text x="{pad_x}" y="{height - 16}" fill="#334155" '
        'font-family="sans-serif" font-size="11">'
        "Legend: [+] Added (green) | [~] Modified (amber) | [-] Removed (red dashed)"
        "</text>"
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="{html.escape(title)}">'
        f"<title>{html.escape(title)}</title>"
        f'<rect width="{width}" height="{height}" fill="#f8fafc" rx="8"/>'
        f'<text x="{pad_x}" y="30" fill="#0f172a" font-family="sans-serif" '
        f'font-size="16" font-weight="700">{html.escape(title)}</text>'
        f"{edges_markup}{''.join(group_svg)}{legend}</svg>"
    )


def _render_diagrams_png(
    manifest: TopologyManifest,
    diff: TopologyDiff | None,
    output_path: Path,
) -> bool:
    """Attempt PNG rendering using optional ``diagrams`` + Graphviz.

    Returns:
        ``True`` if PNG was written successfully, otherwise ``False``.
    """
    diagrams_mod = optional_dependency("diagrams")
    generic_compute = optional_dependency("diagrams.generic.compute")
    if diagrams_mod is None or generic_compute is None:
        return False

    node_status, by_provider = _collect_diff_nodes(manifest, diff)
    cluster_cls: Any = diagrams_mod.Cluster
    diagram_cls: Any = diagrams_mod.Diagram
    node_cls: Any = generic_compute.Rack

    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_base = str(Path(tmpdir) / "stack_plan")
            rendered: dict[str, Any] = {}
            with diagram_cls(
                f"Hexaqueue Stack: {manifest.name}",
                filename=out_base,
                outformat="png",
                show=False,
                direction="LR",
            ):
                for prov in sorted(by_provider):
                    with cluster_cls(prov):
                        for node in sorted(by_provider[prov], key=lambda n: n.id):
                            status = node_status.get(
                                node.id, TopologyChangeKind.UNCHANGED
                            )
                            rendered[node.id] = node_cls(
                                f"{node.display_label()}{_DIFF_BADGES[status]}"
                            )
                for edge in manifest.edges:
                    if edge.source in rendered and edge.target in rendered:
                        rendered[edge.source] >> rendered[edge.target]

            generated = Path(f"{out_base}.png")
            if generated.is_file():
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_bytes(generated.read_bytes())
                return True
    except Exception:
        return False
    return False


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
        diagram.parent.mkdir(parents=True, exist_ok=True)
        suffix = diagram.suffix.lower()
        if suffix in (".mmd", ".mermaid"):
            diagram.write_text(mermaid_text + "\n", encoding="utf-8")
        elif suffix == ".png":
            ok = _render_diagrams_png(manifest, diff, diagram)
            if not ok:
                console.print(
                    "[red]Error:[/red] PNG rendering requires optional 'diagrams' and Graphviz."
                )
                raise typer.Exit(code=1)
        else:
            diagram.write_text(_render_diff_svg(manifest, diff=diff), encoding="utf-8")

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
