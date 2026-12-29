"""Declarative multi-CSP cluster topology domain models and pure planners.

Notes/Architectural Intent:
    Provides the minimal typed topology model for ``hq stack plan`` (#182 phase 0)
    and shared multi-CSP diff/diagram rendering (#314). Pure domain logic with
    no filesystem, Graphviz, OpenTofu, or cloud SDK dependencies so validation,
    diffing, tfvars rendering, and Mermaid output stay hermetically testable.
"""

from __future__ import annotations

import html
import json
from enum import StrEnum

from pydantic import BaseModel, Field

from hexaqueue_core.domain.config import CspProvider


class ComponentKind(StrEnum):
    """Logical Hexaqueue infrastructure component role."""

    BASTION = "bastion"
    CONTROLLER = "controller"
    DATABASE = "database"
    STORAGE_CAS = "storage_cas"
    TELEMETRY = "telemetry"
    WORKER_POOL = "worker_pool"


class LinkTransport(StrEnum):
    """Network transport connecting two topology components."""

    LOCAL = "local"
    PRIVATE_VCN = "private_vcn"
    PUBLIC = "public"
    TAILSCALE = "tailscale"
    VPN = "vpn"


class TopologyChangeKind(StrEnum):
    """Diff classification for a topology node or edge."""

    ADDED = "added"
    MODIFIED = "modified"
    REMOVED = "removed"
    UNCHANGED = "unchanged"


class TopologyNode(BaseModel):
    """Typed declaration of a single infrastructure component in a stack manifest.

    Args:
        id: Unique stable identifier for the component (e.g. ``oci-controller``).
        kind: Logical component role from ``ComponentKind``.
        provider: Target cloud provider from ``CspProvider``.
        region: Optional cloud region (e.g. ``us-phoenix-1``, ``us-west4``).
        zone: Optional availability domain or zone (e.g. ``us-west4-a``).
        label: Optional normalized display label shown in diagrams.
        pool_size: Optional desired/initial instance count for worker pools.
        min_nodes: Optional lower bound for elastic worker pools.
        max_nodes: Optional upper bound for elastic worker pools.
        machine_type: Optional compute shape/machine type.
        spot: Whether the component uses spot/preemptible capacity.
        transport: Default ingress/mesh transport for this component.
        attributes: Extra provider-specific scalar metadata forwarded to tfvars.

    Notes/Architectural Intent:
        Normalized labels live on the domain model rather than being scrubbed
        after SVG rendering so RBAC redaction (#181) and diagram rendering share
        one source of truth.
    """

    id: str = Field(min_length=1)
    kind: ComponentKind
    provider: CspProvider
    region: str | None = None
    zone: str | None = None
    label: str = ""
    pool_size: int | None = Field(default=None, ge=0)
    min_nodes: int | None = Field(default=None, ge=0)
    max_nodes: int | None = Field(default=None, ge=0)
    machine_type: str | None = None
    spot: bool = False
    transport: LinkTransport = LinkTransport.PRIVATE_VCN
    attributes: dict[str, str | int | float | bool] = Field(default_factory=dict)

    def display_label(self) -> str:
        """Return the normalized human-readable label for this component.

        Returns:
            Explicit ``label`` when set, otherwise ``id``.
        """
        return self.label or self.id


class TopologyEdge(BaseModel):
    """Directed control or data link between two topology nodes.

    Args:
        source: Source node ID.
        target: Target node ID.
        transport: Transport protocol/overlay used across the link.
        label: Optional human-readable edge label.
    """

    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    transport: LinkTransport = LinkTransport.PRIVATE_VCN
    label: str = ""


class TopologyManifest(BaseModel):
    """Declarative Hexaqueue multi-CSP stack topology manifest.

    Args:
        name: Logical stack name (e.g. ``prod-oci-gcp``).
        version: Schema version identifier.
        nodes: Declared infrastructure components.
        edges: Declared connectivity links between components.
        defaults: Shared scalar defaults merged into rendered tfvars.
    """

    name: str = Field(min_length=1)
    version: str = "1"
    nodes: list[TopologyNode] = Field(default_factory=list)
    edges: list[TopologyEdge] = Field(default_factory=list)
    defaults: dict[str, str | int | float | bool] = Field(default_factory=dict)

    def providers(self) -> list[CspProvider]:
        """Return sorted unique providers referenced by nodes in this manifest.

        Returns:
            Sorted list of ``CspProvider`` enum members present in ``nodes``.
        """
        return sorted({node.provider for node in self.nodes}, key=lambda p: p.value)


class TopologyNodeDiff(BaseModel):
    """Diff record describing a node change between two topology manifests."""

    id: str
    kind: TopologyChangeKind
    before: TopologyNode | None = None
    after: TopologyNode | None = None
    changed_fields: list[str] = Field(default_factory=list)


class TopologyEdgeDiff(BaseModel):
    """Diff record describing an edge change between two topology manifests."""

    source: str
    target: str
    kind: TopologyChangeKind
    before: TopologyEdge | None = None
    after: TopologyEdge | None = None


class TopologyDiff(BaseModel):
    """Structured diff between a base and target ``TopologyManifest``."""

    nodes: list[TopologyNodeDiff] = Field(default_factory=list)
    edges: list[TopologyEdgeDiff] = Field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        """Return True if any node or edge was added, modified, or removed."""
        return any(n.kind != TopologyChangeKind.UNCHANGED for n in self.nodes) or any(
            e.kind != TopologyChangeKind.UNCHANGED for e in self.edges
        )

    @property
    def added_count(self) -> int:
        """Return count of added nodes and edges."""
        return sum(1 for n in self.nodes if n.kind == TopologyChangeKind.ADDED) + sum(
            1 for e in self.edges if e.kind == TopologyChangeKind.ADDED
        )

    @property
    def modified_count(self) -> int:
        """Return count of modified nodes and edges."""
        return sum(
            1 for n in self.nodes if n.kind == TopologyChangeKind.MODIFIED
        ) + sum(1 for e in self.edges if e.kind == TopologyChangeKind.MODIFIED)

    @property
    def removed_count(self) -> int:
        """Return count of removed nodes and edges."""
        return sum(1 for n in self.nodes if n.kind == TopologyChangeKind.REMOVED) + sum(
            1 for e in self.edges if e.kind == TopologyChangeKind.REMOVED
        )


def _validate_node_bounds(node: TopologyNode) -> list[str]:
    """Return pool-bound validation errors for a single topology node."""
    errors: list[str] = []
    if (
        node.min_nodes is not None
        and node.max_nodes is not None
        and node.min_nodes > node.max_nodes
    ):
        errors.append(
            f"Node '{node.id}' has min_nodes ({node.min_nodes}) > max_nodes ({node.max_nodes})."
        )
    if (
        node.pool_size is not None
        and node.min_nodes is not None
        and node.pool_size < node.min_nodes
    ):
        errors.append(
            f"Node '{node.id}' has pool_size ({node.pool_size}) < min_nodes ({node.min_nodes})."
        )
    if (
        node.pool_size is not None
        and node.max_nodes is not None
        and node.pool_size > node.max_nodes
    ):
        errors.append(
            f"Node '{node.id}' has pool_size ({node.pool_size}) > max_nodes ({node.max_nodes})."
        )
    return errors


def _validate_edge(edge: TopologyEdge, known_ids: dict[str, TopologyNode]) -> list[str]:
    """Return endpoint validation errors for a single topology edge."""
    errors: list[str] = []
    if edge.source == edge.target:
        errors.append(f"Self-referencing edge on node '{edge.source}'.")
    if edge.source not in known_ids:
        errors.append(f"Edge source '{edge.source}' does not match any declared node.")
    if edge.target not in known_ids:
        errors.append(f"Edge target '{edge.target}' does not match any declared node.")
    return errors


def validate_topology(manifest: TopologyManifest) -> list[str]:
    """Validate structural invariants of a ``TopologyManifest``.

    Args:
        manifest: Parsed ``TopologyManifest`` to validate.

    Returns:
        List of human-readable validation error strings (empty when valid).

    Notes/Architectural Intent:
        Checks duplicate IDs, dangling edge endpoints, controller presence,
        self-edges, and inverted pool bounds before rendering tfvars or diagrams.
    """
    errors: list[str] = []
    seen_ids: dict[str, TopologyNode] = {}
    for node in manifest.nodes:
        if node.id in seen_ids:
            errors.append(f"Duplicate node id '{node.id}'.")
        else:
            seen_ids[node.id] = node
        errors.extend(_validate_node_bounds(node))

    if not manifest.nodes:
        errors.append("Topology manifest must declare at least one node.")
    elif not any(n.kind == ComponentKind.CONTROLLER for n in manifest.nodes):
        errors.append("Topology manifest must declare at least one controller node.")

    for edge in manifest.edges:
        errors.extend(_validate_edge(edge, seen_ids))

    return errors


def _changed_node_fields(before: TopologyNode, after: TopologyNode) -> list[str]:
    """Return sorted field names whose values differ between two nodes."""
    before_dump = before.model_dump()
    after_dump = after.model_dump()
    return sorted(
        key for key in before_dump if before_dump.get(key) != after_dump.get(key)
    )


def diff_topologies(base: TopologyManifest, target: TopologyManifest) -> TopologyDiff:
    """Compute a deterministic structural diff between two manifests.

    Args:
        base: Baseline manifest (e.g. from the PR base branch).
        target: Proposed manifest (e.g. from the PR head branch).

    Returns:
        ``TopologyDiff`` classifying every node and edge as added, modified,
        removed, or unchanged.
    """
    base_nodes = {n.id: n for n in base.nodes}
    target_nodes = {n.id: n for n in target.nodes}
    node_diffs: list[TopologyNodeDiff] = []

    for node_id in sorted(set(base_nodes) | set(target_nodes)):
        before = base_nodes.get(node_id)
        after = target_nodes.get(node_id)
        if before is None and after is not None:
            node_diffs.append(
                TopologyNodeDiff(id=node_id, kind=TopologyChangeKind.ADDED, after=after)
            )
        elif after is None and before is not None:
            node_diffs.append(
                TopologyNodeDiff(
                    id=node_id, kind=TopologyChangeKind.REMOVED, before=before
                )
            )
        elif before is not None and after is not None:
            changed = _changed_node_fields(before, after)
            kind = (
                TopologyChangeKind.MODIFIED if changed else TopologyChangeKind.UNCHANGED
            )
            node_diffs.append(
                TopologyNodeDiff(
                    id=node_id,
                    kind=kind,
                    before=before,
                    after=after,
                    changed_fields=changed,
                )
            )

    base_edges = {(e.source, e.target): e for e in base.edges}
    target_edges = {(e.source, e.target): e for e in target.edges}
    edge_diffs: list[TopologyEdgeDiff] = []

    for source, target_id in sorted(set(base_edges) | set(target_edges)):
        before_e = base_edges.get((source, target_id))
        after_e = target_edges.get((source, target_id))
        if before_e is None and after_e is not None:
            edge_diffs.append(
                TopologyEdgeDiff(
                    source=source,
                    target=target_id,
                    kind=TopologyChangeKind.ADDED,
                    after=after_e,
                )
            )
        elif after_e is None and before_e is not None:
            edge_diffs.append(
                TopologyEdgeDiff(
                    source=source,
                    target=target_id,
                    kind=TopologyChangeKind.REMOVED,
                    before=before_e,
                )
            )
        elif before_e is not None and after_e is not None:
            kind = (
                TopologyChangeKind.UNCHANGED
                if before_e.model_dump() == after_e.model_dump()
                else TopologyChangeKind.MODIFIED
            )
            edge_diffs.append(
                TopologyEdgeDiff(
                    source=source,
                    target=target_id,
                    kind=kind,
                    before=before_e,
                    after=after_e,
                )
            )

    return TopologyDiff(nodes=node_diffs, edges=edge_diffs)


type TofuScalar = str | int | float | bool | None
type TofuValue = (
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
        f"# Generated by `hq stack plan` for stack '{manifest.name}'",
        *(f"{key} = {_format_hcl_value(value)}" for key, value in sorted(data.items())),
        "",
    ]
    return "\n".join(lines)


def _mermaid_node_id(raw_id: str) -> str:
    """Sanitize a node identifier for Mermaid syntax."""
    return "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in raw_id)


_MERMAID_BADGES: dict[TopologyChangeKind, str] = {
    TopologyChangeKind.ADDED: " [+]",
    TopologyChangeKind.MODIFIED: " [~]",
    TopologyChangeKind.REMOVED: " [-]",
    TopologyChangeKind.UNCHANGED: "",
}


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
            badge = _MERMAID_BADGES[status]
            text = f"{node.display_label()} ({node.kind.value}){badge}"
            lines.append(f'        {_mermaid_node_id(node.id)}["{html.escape(text)}"]')
        lines.append("    end")

    lines.extend(_render_mermaid_edges(manifest.edges, diff))
    for node_id, status in sorted(node_status.items()):
        if status != TopologyChangeKind.UNCHANGED:
            lines.append(f"    class {_mermaid_node_id(node_id)} {status.value};")

    return "\n".join(lines)


__all__ = [
    "ComponentKind",
    "diff_topologies",
    "LinkTransport",
    "render_tofu_tfvars",
    "render_tofu_tfvars_hcl",
    "render_topology_mermaid",
    "TopologyChangeKind",
    "TopologyDiff",
    "TopologyEdge",
    "TopologyEdgeDiff",
    "TopologyManifest",
    "TopologyNode",
    "TopologyNodeDiff",
    "validate_topology",
]
