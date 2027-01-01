"""Pure OpenTofu variable and Mermaid flowchart renderers for topologies.

Notes/Architectural Intent:
    Emits deterministic ``.tfvars.json`` / HCL ``.tfvars`` payloads aligned with
    ``deploy/tofu/gcp/`` and ``deploy/tofu/oci/``, plus Mermaid diff flowcharts
    for GitHub PR comments and step summaries.
"""

from __future__ import annotations

import html
import json

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.topology.models import (
    ComponentKind,
    TopologyChangeKind,
    TopologyDiff,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
)

PROVIDER_LABELS: dict[str, str] = {
    "oci": "Oracle Cloud (OCI)",
    "gcp": "Google Cloud (GCP)",
    "aws": "Amazon Web Services (AWS)",
    "azure": "Microsoft Azure",
    "local": "Local Workstations",
}

PROVIDER_BOX_COLORS: dict[str, str] = {
    "oci": "#0ea5e9",
    "gcp": "#3b82f6",
    "aws": "#f59e0b",
    "azure": "#6366f1",
    "local": "#64748b",
    "onprem": "#64748b",
}

DIFF_BADGES: dict[TopologyChangeKind, str] = {
    TopologyChangeKind.ADDED: " [+]",
    TopologyChangeKind.IMPLIED: " [i]",
    TopologyChangeKind.MODIFIED: " [~]",
    TopologyChangeKind.REMOVED: " [-]",
    TopologyChangeKind.UNCHANGED: "",
}

DIFF_EDGE_COLORS: dict[TopologyChangeKind, str] = {
    TopologyChangeKind.ADDED: "#16a34a",
    TopologyChangeKind.IMPLIED: "#0284c7",
    TopologyChangeKind.MODIFIED: "#d97706",
    TopologyChangeKind.REMOVED: "#dc2626",
    TopologyChangeKind.UNCHANGED: "#64748b",
}

DIFF_FILL_STROKE: dict[TopologyChangeKind, tuple[str, str, str]] = {
    TopologyChangeKind.ADDED: ("#dcfce7", "#16a34a", "#14532d"),
    TopologyChangeKind.IMPLIED: ("#e0f2fe", "#0284c7", "#0c4a6e"),
    TopologyChangeKind.MODIFIED: ("#fef3c7", "#d97706", "#78350f"),
    TopologyChangeKind.REMOVED: ("#fee2e2", "#dc2626", "#7f1d1d"),
    TopologyChangeKind.UNCHANGED: ("#f1f5f9", "#475569", "#0f172a"),
}


def component_icon_role(kind: ComponentKind) -> str:
    """Map a ``ComponentKind`` to its canonical icon role name.

    Args:
        kind: Logical component kind from the topology domain model.

    Returns:
        Icon role string: ``"database"``, ``"storage"``, ``"secret_store"``, or
        ``"compute"``.

    Notes/Architectural Intent:
        Keeps icon role mapping pure in ``domain/`` so ``diagrams`` adapters
        can translate any ``ComponentKind`` to provider-native icons without
        importing ``diagrams`` inside the domain package.
    """
    if kind == ComponentKind.DATABASE:
        return "database"
    if kind == ComponentKind.SECRET_STORE:
        return "secret_store"
    if kind in {ComponentKind.STORAGE_CAS, ComponentKind.IMAGE_STORE}:
        return "storage"
    return "compute"


def collect_topology_diff_nodes(
    manifest: TopologyManifest,
    diff: TopologyDiff | None,
) -> tuple[dict[str, TopologyChangeKind], dict[str, list[TopologyNode]]]:
    """Group manifest and removed nodes by CSP and return diff statuses.

    Args:
        manifest: Target ``TopologyManifest`` to project.
        diff: Optional ``TopologyDiff`` whose removed nodes should be retained.

    Returns:
        Tuple of ``(node_status_by_id, nodes_by_provider_value)``.

    Notes/Architectural Intent:
        Shared between the pure fallback SVG renderer and the optional
        ``diagrams`` adapter so both surfaces always render identical nodes,
        CSP groupings, and diff statuses.
    """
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


TofuScalar = str | int | float | bool | None
TofuValue = (
    TofuScalar
    | list[TofuScalar]
    | dict[str, TofuScalar]
    | dict[str, dict[str, TofuScalar]]
)


def render_tofu_tfvars(
    manifest: TopologyManifest,
    provider: CspProvider | None = None,
) -> dict[str, TofuValue]:
    """Render OpenTofu input variables dictionary from a ``TopologyManifest``.

    Args:
        manifest: Validated stack topology manifest.
        provider: Optional CSP filter to emit provider-scoped vars (e.g. GCP module).

    Returns:
        Deterministic dictionary suitable for writing as ``*.tfvars.json``.

    Notes/Architectural Intent:
        Maps provider-scoped worker pools directly to the shared output/input
        contract used by ``deploy/tofu/gcp/`` (``region``, ``zone``,
        ``machine_type``, ``spot``, ``initial_target_size``) and ``deploy/tofu/oci/``.
    """
    selected_nodes = [
        n for n in manifest.nodes if provider is None or n.provider == provider
    ]
    result: dict[str, TofuValue] = dict(sorted(manifest.defaults.items()))
    result["stack_name"] = manifest.name
    if provider is not None:
        result["provider"] = provider.value.lower()

    worker_pools = [n for n in selected_nodes if n.kind == ComponentKind.WORKER_POOL]
    if worker_pools:
        primary = sorted(worker_pools, key=lambda n: n.id)[0]
        if primary.region:
            result["region"] = primary.region
        if primary.zone:
            result["zone"] = primary.zone
        if primary.machine_type:
            result["machine_type"] = primary.machine_type
        result["spot"] = primary.spot
        if primary.pool_size is not None:
            result["initial_target_size"] = primary.pool_size
        for key, value in sorted(primary.attributes.items()):
            result[key] = value

    components: dict[str, dict[str, TofuScalar]] = {
        node.id: {
            "kind": node.kind.value,
            "provider": node.provider.value.lower(),
            "region": node.region,
            "zone": node.zone,
            "label": node.display_label(),
            "pool_size": node.pool_size,
            "min_nodes": node.min_nodes,
            "max_nodes": node.max_nodes,
            "machine_type": node.machine_type,
            "spot": node.spot,
            "transport": node.transport.value,
        }
        for node in sorted(selected_nodes, key=lambda n: n.id)
    }
    result["components"] = components
    return result


def _format_hcl_value(value: object) -> str:
    """Format a scalar, list, or dict as an HCL literal."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(_format_hcl_value(item) for item in value) + "]"
    if isinstance(value, dict):
        items = [
            f"  {json.dumps(str(k))} = {_format_hcl_value(v)}"
            for k, v in sorted(value.items())
        ]
        return "{\n" + "\n".join(items) + "\n}"
    if value is None:
        return "null"
    return json.dumps(str(value))


def render_tofu_tfvars_hcl(
    manifest: TopologyManifest,
    provider: CspProvider | None = None,
) -> str:
    """Render HCL-formatted ``.tfvars`` text from a ``TopologyManifest``.

    Args:
        manifest: Validated stack topology manifest.
        provider: Optional CSP filter to emit provider-scoped vars.

    Returns:
        Deterministic HCL variable assignment file content.
    """
    data = render_tofu_tfvars(manifest, provider=provider)
    lines = [
        f"# Generated by `hq topology plan` for topology '{manifest.name}'",
        *(f"{key} = {_format_hcl_value(value)}" for key, value in sorted(data.items())),
        "",
    ]
    return "\n".join(lines)


def _mermaid_node_id(raw_id: str) -> str:
    """Sanitize a node identifier for Mermaid syntax."""
    return "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in raw_id)


def _collect_node_statuses(
    diff: TopologyDiff | None,
) -> tuple[dict[str, TopologyChangeKind], list[TopologyNode]]:
    """Extract node diff status mapping and removed nodes from an optional diff."""
    node_status: dict[str, TopologyChangeKind] = {}
    removed_nodes: list[TopologyNode] = []
    if diff is not None:
        for nd in diff.nodes:
            node_status[nd.id] = nd.kind
            if nd.kind == TopologyChangeKind.REMOVED and nd.before is not None:
                removed_nodes.append(nd.before)
    return node_status, removed_nodes


def _render_mermaid_edges(
    edges: list[TopologyEdge],
    diff: TopologyDiff | None,
) -> list[str]:
    """Render Mermaid edge lines including removed edges from an optional diff."""
    edge_status: dict[tuple[str, str], TopologyChangeKind] = {}
    removed_edges: list[TopologyEdge] = []
    if diff is not None:
        for ed in diff.edges:
            edge_status[(ed.source, ed.target)] = ed.kind
            if ed.kind == TopologyChangeKind.REMOVED and ed.before is not None:
                removed_edges.append(ed.before)

    edge_lines: list[str] = []
    for edge in [*edges, *removed_edges]:
        src = _mermaid_node_id(edge.source)
        dst = _mermaid_node_id(edge.target)
        label = html.escape(edge.label or edge.transport.value)
        kind = edge_status.get((edge.source, edge.target), TopologyChangeKind.UNCHANGED)
        if kind == TopologyChangeKind.ADDED:
            edge_lines.append(f'    {src} ==>|"{label} [+]"| {dst}')
        elif kind == TopologyChangeKind.REMOVED:
            edge_lines.append(f'    {src} -.->|"{label} [-]"| {dst}')
        else:
            edge_lines.append(f'    {src} -->|"{label}"| {dst}')
    return edge_lines


def render_topology_mermaid(
    manifest: TopologyManifest,
    diff: TopologyDiff | None = None,
) -> str:
    """Render a Mermaid flowchart of a topology with optional diff highlighting.

    Args:
        manifest: Target ``TopologyManifest`` to render.
        diff: Optional ``TopologyDiff`` adding color-coded classes for added,
            modified, and removed nodes and edges.

    Returns:
        Mermaid ``flowchart LR`` source string safe for PR comments and summaries.
    """
    node_status, removed_nodes = _collect_node_statuses(diff)
    by_provider: dict[str, list[TopologyNode]] = {}
    for node in [*manifest.nodes, *removed_nodes]:
        by_provider.setdefault(node.provider.value, []).append(node)

    lines = [
        "flowchart LR",
        "    classDef added fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d;",
        "    classDef modified fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#78350f;",
        "    classDef removed fill:#fee2e2,stroke:#dc2626,stroke-width:2px,stroke-dasharray: 5 5,color:#7f1d1d;",
    ]

    for prov in sorted(by_provider):
        nodes = sorted(by_provider[prov], key=lambda n: n.id)
        region_hint = next((n.region for n in nodes if n.region), "")
        subgraph_title = f"{prov} {region_hint}".strip()
        lines.append(
            f'    subgraph sg_{_mermaid_node_id(prov)}["{html.escape(subgraph_title)}"]'
        )
        for node in nodes:
            status = node_status.get(node.id, TopologyChangeKind.UNCHANGED)
            badge = DIFF_BADGES[status]
            text = f"{node.display_label()} ({node.kind.value}){badge}"
            lines.append(f'        {_mermaid_node_id(node.id)}["{html.escape(text)}"]')
        lines.append("    end")

    lines.extend(_render_mermaid_edges(manifest.edges, diff))
    for node_id, status in sorted(node_status.items()):
        if status != TopologyChangeKind.UNCHANGED:
            lines.append(f"    class {_mermaid_node_id(node_id)} {status.value};")

    return "\n".join(lines)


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
        color = DIFF_EDGE_COLORS[status]
        dash = ' stroke-dasharray="5 3"' if status == TopologyChangeKind.REMOVED else ""
        edge_svg.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
            f'stroke="{color}" stroke-width="2"{dash}/>'
        )
    return "".join(edge_svg)


def render_topology_svg(
    manifest: TopologyManifest,
    diff: TopologyDiff | None = None,
) -> str:
    """Render a self-contained accessible SVG grouped by CSP with diff colors.

    Args:
        manifest: Target ``TopologyManifest`` to render.
        diff: Optional ``TopologyDiff`` highlighting added/modified/removed items.

    Returns:
        Inline SVG markup string with ``<title>``, ``role="img"``,
        ``aria-label``, per-CSP bounding boxes, and color-coded diff edges.

    Notes/Architectural Intent:
        Pure-Python fallback shared by ``hq topology plan --diagram`` when
        Graphviz/``diagrams`` is unavailable. Uses the same CSP labels, node
        grouping, and diff badges as the Graphviz adapter.
    """
    node_status, by_provider = collect_topology_diff_nodes(manifest, diff)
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
        prov_lower = prov.lower()
        border = PROVIDER_BOX_COLORS.get(prov_lower, "#475569")
        region = next((n.region for n in nodes if n.region), "")
        box_title = f"{PROVIDER_LABELS.get(prov_lower, prov)} {region}".strip()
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
            fill, stroke, text_color = DIFF_FILL_STROKE[status]
            dash = (
                ' stroke-dasharray="5 3"'
                if status == TopologyChangeKind.REMOVED
                else ""
            )
            label = f"{node.display_label()} ({node.kind.value}){DIFF_BADGES[status]}"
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


__all__ = [
    "collect_topology_diff_nodes",
    "component_icon_role",
    "DIFF_BADGES",
    "DIFF_EDGE_COLORS",
    "DIFF_FILL_STROKE",
    "PROVIDER_BOX_COLORS",
    "PROVIDER_LABELS",
    "render_tofu_tfvars",
    "render_tofu_tfvars_hcl",
    "render_topology_mermaid",
    "render_topology_svg",
    "TofuScalar",
    "TofuValue",
]
