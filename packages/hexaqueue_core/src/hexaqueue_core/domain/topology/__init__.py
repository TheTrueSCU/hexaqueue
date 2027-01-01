"""Declarative multi-CSP cluster topology domain models and pure planners.

Notes/Architectural Intent:
    Subpackage housing pure topology models, validation, diffing, and tfvars /
    Mermaid renderers for ``hq topology plan`` (#182 phase 0) and shared multi-CSP
    diagramming (#314). Re-exports the full public surface so callers can
    continue importing directly from ``hexaqueue_core.domain.topology``.
"""

from hexaqueue_core.domain.topology.diff import diff_topologies
from hexaqueue_core.domain.topology.drift import (
    CapacityDriftStatus,
    PoolEnvelopeDrift,
    TopologyComparisonMatrix,
    TopologyDriftReport,
    assess_capacity_drift,
    compare_stack_and_live,
)
from hexaqueue_core.domain.topology.inference import infer_topology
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
from hexaqueue_core.domain.topology.redaction import redact_topology_manifest
from hexaqueue_core.domain.topology.renderers import (
    DIFF_BADGES,
    DIFF_EDGE_COLORS,
    DIFF_FILL_STROKE,
    PROVIDER_BOX_COLORS,
    PROVIDER_LABELS,
    TofuScalar,
    TofuValue,
    collect_topology_diff_nodes,
    component_icon_role,
    render_tofu_tfvars,
    render_tofu_tfvars_hcl,
    render_topology_mermaid,
    render_topology_svg,
)
from hexaqueue_core.domain.topology.validation import validate_topology

__all__ = [
    "assess_capacity_drift",
    "CapacityDriftStatus",
    "collect_topology_diff_nodes",
    "compare_stack_and_live",
    "component_icon_role",
    "ComponentKind",
    "DIFF_BADGES",
    "DIFF_EDGE_COLORS",
    "DIFF_FILL_STROKE",
    "diff_topologies",
    "infer_topology",
    "LinkTransport",
    "PoolEnvelopeDrift",
    "PROVIDER_BOX_COLORS",
    "PROVIDER_LABELS",
    "redact_topology_manifest",
    "render_tofu_tfvars",
    "render_tofu_tfvars_hcl",
    "render_topology_mermaid",
    "render_topology_svg",
    "TofuScalar",
    "TofuValue",
    "TopologyChangeKind",
    "TopologyComparisonMatrix",
    "TopologyDiff",
    "TopologyDriftReport",
    "TopologyEdge",
    "TopologyEdgeDiff",
    "TopologyManifest",
    "TopologyNode",
    "TopologyNodeDiff",
    "validate_topology",
]
