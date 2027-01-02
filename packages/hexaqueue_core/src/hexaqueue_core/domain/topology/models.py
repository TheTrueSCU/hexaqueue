"""Typed Pydantic models and enums for declarative multi-CSP topologies.

Notes/Architectural Intent:
    Pure data contracts shared across validation, diffing, OpenTofu variable
    rendering, and diagram projection (#182 phase 0, #314). Normalized labels
    live on the model so RBAC redaction (#181) and diagram rendering share one
    source of truth.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from hexaqueue_core.domain.config import CspProvider


class ComponentKind(StrEnum):
    """Logical Hexaqueue infrastructure component role."""

    BASTION = "bastion"
    CONTROLLER = "controller"
    DATABASE = "database"
    IMAGE_STORE = "image_store"
    SECRET_STORE = "secret_store"  # noqa: S105
    STORAGE_CAS = "storage_cas"
    TELEMETRY = "telemetry"
    WORKER_POOL = "worker_pool"
    WORKSTATION = "workstation"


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
    IMPLIED = "implied"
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
    inferred: bool = False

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
    inferred: bool = False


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
    def implied_count(self) -> int:
        """Return count of nodes and edges converted from explicit to implied."""
        return sum(1 for n in self.nodes if n.kind == TopologyChangeKind.IMPLIED) + sum(
            1 for e in self.edges if e.kind == TopologyChangeKind.IMPLIED
        )

    @property
    def removed_count(self) -> int:
        """Return count of removed nodes and edges."""
        return sum(1 for n in self.nodes if n.kind == TopologyChangeKind.REMOVED) + sum(
            1 for e in self.edges if e.kind == TopologyChangeKind.REMOVED
        )


__all__ = [
    "ComponentKind",
    "LinkTransport",
    "TopologyChangeKind",
    "TopologyDiff",
    "TopologyEdge",
    "TopologyEdgeDiff",
    "TopologyManifest",
    "TopologyNode",
    "TopologyNodeDiff",
]
