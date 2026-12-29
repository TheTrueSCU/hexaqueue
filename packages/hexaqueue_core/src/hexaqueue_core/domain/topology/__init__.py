"""Declarative multi-CSP cluster topology domain models and pure planners.

Notes/Architectural Intent:
    Subpackage housing pure topology models, validation, diffing, and tfvars /
    Mermaid renderers for ``hq stack plan`` (#182 phase 0) and shared multi-CSP
    diagramming (#314). Re-exports the full public surface so callers can
    continue importing directly from ``hexaqueue_core.domain.topology``.
"""

from hexaqueue_core.domain.topology.diff import diff_topologies
from hexaqueue_core.domain.topology.models import (
    ComponentKind,
    LinkTransport,
    TopologyChangeKind,
    TopologyDiff,
    TopologyEdge,
    TopologyEdgeDiff,
    TopologyManifest,
    TopologyNode,
    TopologyNodeDiff,
)
from hexaqueue_core.domain.topology.renderers import (
    TofuScalar,
    TofuValue,
    render_tofu_tfvars,
    render_tofu_tfvars_hcl,
    render_topology_mermaid,
)
from hexaqueue_core.domain.topology.validation import validate_topology

__all__ = [
    "ComponentKind",
    "diff_topologies",
    "LinkTransport",
    "render_tofu_tfvars",
    "render_tofu_tfvars_hcl",
    "render_topology_mermaid",
    "TofuScalar",
    "TofuValue",
    "TopologyChangeKind",
    "TopologyDiff",
    "TopologyEdge",
    "TopologyEdgeDiff",
    "TopologyManifest",
    "TopologyNode",
    "TopologyNodeDiff",
    "validate_topology",
]
