"""Projection of live worker telemetry into declarative ``TopologyManifest`` models.

Notes/Architectural Intent:
    Lives in ``hexaqueue_dashboard`` so ``hexaqueue_core`` never imports
    ``hexaqueue_worker``. Enables desired-vs-live stack drift checks via
    ``diff_topologies``, unified RBAC redaction via ``redact_topology_manifest``,
    and shared rendering via ``render_topology_diagram`` (#181, #182, #314).
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.images import (
    ImageArch,
    ImageBuildTrigger,
    ImageLifecycleState,
    ImagePointerCatalog,
    WorkerImageRecord,
)
from hexaqueue_core.domain.pool import ClusterScalingSnapshot, InstancePoolState
from hexaqueue_core.domain.topology import (
    ComponentKind,
    LinkTransport,
    TopologyEdge,
    TopologyManifest,
    TopologyNode,
    infer_topology,
)
from hexaqueue_dashboard.adapters.ui.nodes_view.topology import (
    _desired_nodes_by_provider,
    _group_topology_nodes,
)
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse

_PROVIDER_MAP: dict[str, CspProvider] = {
    "aws": CspProvider.AWS,
    "azure": CspProvider.AZURE,
    "gcp": CspProvider.GCP,
    "local": CspProvider.LOCAL,
    "oci": CspProvider.OCI,
    "onprem": CspProvider.ONPREM,
}

_DEFAULT_TOPOLOGY_PATH = Path("deploy/topologies/oci-gcp.yaml")
_DEFAULT_IMAGE_POINTERS_PATH = Path("deploy/topologies/worker-images.yaml")


def load_default_topology_manifest(
    path: Path | str | None = None,
) -> TopologyManifest | None:
    """Load and infer the canonical desired ``TopologyManifest`` from YAML.

    Args:
        path: Optional explicit manifest path. Defaults to
            ``HEXAQUEUE_TOPOLOGY_MANIFEST`` or ``deploy/topologies/oci-gcp.yaml``.

    Returns:
        Inferred ``TopologyManifest`` when the file exists and parses cleanly,
        otherwise ``None``.
    """
    env_path = (os.environ.get("HEXAQUEUE_TOPOLOGY_MANIFEST") or "").strip()
    candidate = (
        Path(path) if path is not None else Path(env_path or _DEFAULT_TOPOLOGY_PATH)
    )
    if not candidate.is_file():
        return None
    try:
        raw = yaml.safe_load(candidate.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        return infer_topology(TopologyManifest.model_validate(raw))
    except Exception:  # noqa: BLE001
        return None


def load_default_image_catalog(
    path: Path | str | None = None,
) -> ImagePointerCatalog | None:
    """Load pinned golden image pointers from ``worker-images.yaml``.

    Args:
        path: Optional explicit pointer file path. Defaults to
            ``HEXAQUEUE_IMAGE_POINTERS_FILE`` or
            ``deploy/topologies/worker-images.yaml``.

    Returns:
        Validated ``ImagePointerCatalog`` when present and valid, else ``None``.
    """
    env_path = (os.environ.get("HEXAQUEUE_IMAGE_POINTERS_FILE") or "").strip()
    candidate = (
        Path(path)
        if path is not None
        else Path(env_path or _DEFAULT_IMAGE_POINTERS_PATH)
    )
    if not candidate.is_file():
        return None
    try:
        raw = yaml.safe_load(candidate.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        return ImagePointerCatalog.model_validate(raw)
    except Exception:  # noqa: BLE001
        return None


def image_catalog_to_records(
    catalog: ImagePointerCatalog | None,
) -> list[WorkerImageRecord]:
    """Project pinned ``ImagePointerCatalog`` slots into table records.

    Args:
        catalog: Optional ``ImagePointerCatalog`` loaded from ``worker-images.yaml``.

    Returns:
        List of ``WorkerImageRecord`` entries representing active/previous pins.
    """
    if catalog is None:
        return []
    records: list[WorkerImageRecord] = []
    for pointer in catalog.pointers.values():
        if pointer.active_image_id:
            records.append(
                WorkerImageRecord(
                    image_id=pointer.active_image_id,
                    csp=pointer.csp,
                    region=pointer.region,
                    arch=ImageArch(pointer.arch),
                    state=ImageLifecycleState.ACTIVE,
                    trigger=ImageBuildTrigger.ROUTINE,
                    build_date=pointer.updated_at or "",
                    trivy_status="passed",
                )
            )
        if pointer.previous_image_id:
            records.append(
                WorkerImageRecord(
                    image_id=pointer.previous_image_id,
                    csp=pointer.csp,
                    region=pointer.region,
                    arch=ImageArch(pointer.arch),
                    state=ImageLifecycleState.PREVIOUS,
                    trigger=ImageBuildTrigger.ROUTINE,
                    build_date=pointer.updated_at or "",
                    trivy_status="passed",
                )
            )
    return records


def _to_csp_provider(provider_key: str) -> CspProvider:
    """Convert normalized lowercase provider key to ``CspProvider`` enum."""
    return _PROVIDER_MAP.get(provider_key.lower(), CspProvider.OCI)


def _append_control_plane(
    manifest_nodes: list[TopologyNode],
    manifest_edges: list[TopologyEdge],
) -> None:
    """Append fixed OCI control-plane, database, and CAS storage nodes."""
    manifest_nodes.extend(
        [
            TopologyNode(
                id="oci-controller",
                kind=ComponentKind.CONTROLLER,
                provider=CspProvider.OCI,
                label="Controller (hexaqueue-server)",
                transport=LinkTransport.PRIVATE_VCN,
            ),
            TopologyNode(
                id="oci-adb",
                kind=ComponentKind.DATABASE,
                provider=CspProvider.OCI,
                label="Oracle ADB (hexaqueue_tp)",
                transport=LinkTransport.PRIVATE_VCN,
            ),
            TopologyNode(
                id="oci-cas",
                kind=ComponentKind.STORAGE_CAS,
                provider=CspProvider.OCI,
                label="Collateral CAS (OCI Bucket)",
                transport=LinkTransport.PRIVATE_VCN,
            ),
        ]
    )
    manifest_edges.extend(
        [
            TopologyEdge(
                source="oci-controller",
                target="oci-adb",
                transport=LinkTransport.PRIVATE_VCN,
                label="mTLS / ADB",
            ),
            TopologyEdge(
                source="oci-controller",
                target="oci-cas",
                transport=LinkTransport.PRIVATE_VCN,
                label="presigned URL",
            ),
        ]
    )


def _append_worker_node(
    manifest_nodes: list[TopologyNode],
    manifest_edges: list[TopologyEdge],
    *,
    node_id: str,
    provider: CspProvider,
    transport: LinkTransport,
    edge_label: str,
    label: str | None = None,
    attributes: dict[str, str | int | float | bool] | None = None,
    kind: ComponentKind = ComponentKind.WORKER_POOL,
) -> None:
    """Append a single worker/ghost node and its edge from ``oci-controller``."""
    manifest_nodes.append(
        TopologyNode(
            id=node_id,
            kind=kind,
            provider=provider,
            label=label or node_id,
            transport=transport,
            attributes=attributes or {},
        )
    )
    manifest_edges.append(
        TopologyEdge(
            source="oci-controller",
            target=node_id,
            transport=transport,
            label=edge_label,
        )
    )


def _append_image_stores_and_idle_pools(
    manifest_nodes: list[TopologyNode],
    manifest_edges: list[TopologyEdge],
    image_catalog: ImagePointerCatalog | None,
) -> None:
    """Ensure every configured regional image store and pool stays visible."""
    if image_catalog is None:
        return

    existing_worker_ids_by_csp: dict[CspProvider, list[str]] = {}
    for node in manifest_nodes:
        if node.kind == ComponentKind.WORKER_POOL and node.attributes.get("role") != (
            "workstation"
        ):
            existing_worker_ids_by_csp.setdefault(node.provider, []).append(node.id)

    for pointer in image_catalog.pointers.values():
        csp = pointer.csp
        csp_key = csp.value.lower()
        region_slug = pointer.region.replace("_", "-")
        store_id = f"{csp_key}-{region_slug}-images"
        pin_label = pointer.active_image_id or "unpinned"
        store_label = f"{csp.value} Custom Images ({pointer.region})\n{pin_label}"
        transport = (
            LinkTransport.PRIVATE_VCN
            if csp == CspProvider.OCI
            else LinkTransport.PUBLIC
        )
        manifest_nodes.append(
            TopologyNode(
                id=store_id,
                kind=ComponentKind.IMAGE_STORE,
                provider=csp,
                region=pointer.region,
                label=store_label,
                transport=LinkTransport.PRIVATE_VCN,
                inferred=True,
                attributes={"active_image_id": pin_label},
            )
        )
        manifest_edges.append(
            TopologyEdge(
                source="oci-controller",
                target=store_id,
                transport=transport,
                label="manage images",
                inferred=True,
            )
        )

        pool_targets = existing_worker_ids_by_csp.get(csp, [])
        if not pool_targets:
            idle_id = f"{csp_key}-pool-idle"
            edge_transport = (
                LinkTransport.PRIVATE_VCN
                if csp == CspProvider.OCI
                else LinkTransport.TAILSCALE
            )
            edge_label = "private VCN" if csp == CspProvider.OCI else "Tailscale mesh"
            _append_worker_node(
                manifest_nodes,
                manifest_edges,
                node_id=idle_id,
                provider=csp,
                transport=edge_transport,
                edge_label=edge_label,
                label=f"{csp.value} Pool (0 idle)",
                attributes={"idle": True},
            )
            pool_targets = [idle_id]
            existing_worker_ids_by_csp[csp] = pool_targets

        for target_id in pool_targets:
            manifest_edges.append(
                TopologyEdge(
                    source=store_id,
                    target=target_id,
                    transport=LinkTransport.PRIVATE_VCN,
                    label="pinned image",
                    inferred=True,
                )
            )


def _annotate_image_store_pins(
    manifest_nodes: list[TopologyNode],
    image_catalog: ImagePointerCatalog | None,
) -> list[TopologyNode]:
    """Attach active pinned image IDs to matching regional ``image_store`` nodes."""
    if image_catalog is None:
        return manifest_nodes
    pins_by_loc: dict[tuple[str, str], list[str]] = {}
    for pointer in image_catalog.pointers.values():
        if pointer.active_image_id:
            pins_by_loc.setdefault((pointer.csp.value, pointer.region), []).append(
                f"{pointer.arch}: {pointer.active_image_id}"
            )
    updated: list[TopologyNode] = []
    for node in manifest_nodes:
        if node.kind == ComponentKind.IMAGE_STORE and node.region:
            pins = pins_by_loc.get((node.provider.value, node.region), [])
            if pins:
                node = node.model_copy(
                    update={
                        "label": f"{node.display_label()}\n({len(pins)} pinned)",
                        "attributes": {**node.attributes, "pinned": len(pins)},
                    }
                )
        updated.append(node)
    return updated


def _add_live_worker_node(
    manifest_nodes: list[TopologyNode],
    manifest_edges: list[TopologyEdge],
    existing_ids: set[str],
    controller_id: str,
    *,
    node_id: str,
    provider: CspProvider,
    transport: LinkTransport,
    edge_label: str,
    label: str | None = None,
    attributes: dict[str, str | int | float | bool] | None = None,
    kind: ComponentKind = ComponentKind.WORKER_POOL,
) -> None:
    """Append a live worker or ghost node onto an overlaid manifest if absent."""
    if node_id in existing_ids:
        return
    existing_ids.add(node_id)
    manifest_nodes.append(
        TopologyNode(
            id=node_id,
            kind=kind,
            provider=provider,
            label=label or node_id,
            transport=transport,
            attributes=attributes or {},
        )
    )
    manifest_edges.append(
        TopologyEdge(
            source=controller_id,
            target=node_id,
            transport=transport,
            label=edge_label,
        )
    )


def _overlay_provisioning_ghosts(
    manifest_nodes: list[TopologyNode],
    manifest_edges: list[TopologyEdge],
    existing_ids: set[str],
    controller_id: str,
    *,
    scaling: ClusterScalingSnapshot | None,
    oci_live_count: int,
    other_cloud_pools: dict[str, list[NodeTelemetryPulse]],
    skip_providers: set[CspProvider] | None = None,
) -> None:
    """Append ``[PROVISIONING]`` or ``[STALLED]`` ghost nodes for scaling deficits."""
    desired_by_provider = _desired_nodes_by_provider(scaling)
    is_stalled = scaling is not None and scaling.scaling_status == "STALLED"
    ghost_tag = "[STALLED]" if is_stalled else "[PROVISIONING]"
    for prov_key, desired in sorted(desired_by_provider.items()):
        csp = _to_csp_provider(prov_key)
        if skip_providers and csp in skip_providers:
            continue
        live_count = (
            oci_live_count
            if prov_key == "oci"
            else len(other_cloud_pools.get(prov_key, []))
        )
        missing = max(0, desired - live_count)
        transport = (
            LinkTransport.PRIVATE_VCN if prov_key == "oci" else LinkTransport.TAILSCALE
        )
        edge_label = "private VCN" if prov_key == "oci" else "Tailscale mesh"
        for idx in range(missing):
            ghost_id = f"{prov_key}-provisioning-{idx + 1}"
            _add_live_worker_node(
                manifest_nodes,
                manifest_edges,
                existing_ids,
                controller_id,
                node_id=ghost_id,
                provider=csp,
                transport=transport,
                edge_label=edge_label,
                label=f"{ghost_id} {ghost_tag}",
                attributes={"provisioning": True},
            )


def _format_pool_count_suffix(
    current_nodes: int,
    desired_nodes: int,
    ready_nodes: int,
    *,
    is_stalled: bool,
) -> str:
    """Format live ``[cur/des nodes]`` suffix with optional provisioning count."""
    provisioning = max(0, desired_nodes - ready_nodes)
    base = f"[{current_nodes}/{desired_nodes} nodes]"
    if provisioning > 0:
        state_tag = "stalled" if is_stalled else "provisioning"
        return f"{base} (+{provisioning} {state_tag})"
    return base


def _match_pool_state_by_display_name(
    node: TopologyNode,
    provider_states: list[InstancePoolState],
) -> InstancePoolState | None:
    """Match a ``worker_pool`` node to a unique ``InstancePoolState`` by display name."""
    if not provider_states:
        return None
    node_tokens = {
        tok
        for source in (node.id, node.machine_type or "")
        for tok in source.replace(".", "-").replace("_", "-").lower().split("-")
        if tok
        and tok
        not in {
            "oci",
            "gcp",
            "aws",
            "azure",
            "pool",
            "flex",
            "vm",
            "standard",
            "hq",
            "worker",
        }
    }
    if not node_tokens:
        return None
    matches = []
    for ps in provider_states:
        name = str(getattr(ps, "display_name", "") or "").lower()
        if not name:
            continue
        ps_tokens = {
            tok
            for tok in name.replace(".", "-").replace("_", "-").split("-")
            if tok
            and tok
            not in {"oci", "gcp", "aws", "azure", "pool", "flex", "hq", "worker"}
        }
        if node_tokens & ps_tokens:
            matches.append(ps)
    return matches[0] if len(matches) == 1 else None


def _annotate_worker_pool_counts(
    manifest_nodes: list[TopologyNode],
    scaling: ClusterScalingSnapshot | None,
) -> list[TopologyNode]:
    """Attach live ``current/desired`` node counts onto matching ``worker_pool`` nodes."""
    if scaling is None or not scaling.pool_states:
        return manifest_nodes
    is_stalled = scaling.scaling_status == "STALLED"
    states_by_provider: dict[CspProvider, list[InstancePoolState]] = {}
    for ps in scaling.pool_states.values():
        states_by_provider.setdefault(ps.provider, []).append(ps)
    pool_nodes_by_provider: dict[CspProvider, int] = {}
    for node in manifest_nodes:
        if node.kind == ComponentKind.WORKER_POOL:
            pool_nodes_by_provider[node.provider] = (
                pool_nodes_by_provider.get(node.provider, 0) + 1
            )
    updated: list[TopologyNode] = []
    for node in manifest_nodes:
        if node.kind == ComponentKind.WORKER_POOL:
            pool_id = str(node.attributes.get("pool_id") or "").strip()
            ps = scaling.pool_states.get(pool_id) if pool_id else None
            if ps is None:
                prov_states = states_by_provider.get(node.provider, [])
                if (
                    len(prov_states) == 1
                    and pool_nodes_by_provider.get(node.provider) == 1
                ):
                    ps = prov_states[0]
                else:
                    ps = _match_pool_state_by_display_name(node, prov_states)
            if ps is not None:
                suffix = _format_pool_count_suffix(
                    ps.current_nodes,
                    ps.desired_nodes,
                    ps.ready_nodes,
                    is_stalled=is_stalled,
                )
                node = node.model_copy(
                    update={"label": f"{node.display_label()}\n{suffix}"}
                )
        updated.append(node)
    return updated


def _overlay_live_on_base(
    base_manifest: TopologyManifest,
    nodes: list[NodeTelemetryPulse],
    scaling: ClusterScalingSnapshot | None,
    *,
    name: str,
    image_catalog: ImagePointerCatalog | None,
) -> TopologyManifest:
    """Overlay live worker telemetry and pinned images onto a desired manifest."""
    manifest_nodes = _annotate_image_store_pins(
        list(base_manifest.nodes), image_catalog
    )
    manifest_nodes = _annotate_worker_pool_counts(manifest_nodes, scaling)
    manifest_edges = list(base_manifest.edges)
    existing_ids = {n.id for n in manifest_nodes}
    declared_pool_providers = {
        n.provider for n in manifest_nodes if n.kind == ComponentKind.WORKER_POOL
    }
    controller_id = next(
        (n.id for n in manifest_nodes if n.kind == ComponentKind.CONTROLLER),
        "oci-controller",
    )
    baseline_nodes, oci_pool_nodes, other_cloud_pools, local_by_tier = (
        _group_topology_nodes(nodes)
    )

    for pulse in baseline_nodes:
        _add_live_worker_node(
            manifest_nodes,
            manifest_edges,
            existing_ids,
            controller_id,
            node_id=pulse.worker_id,
            provider=CspProvider.OCI,
            transport=LinkTransport.LOCAL,
            edge_label="localhost / VCN",
            attributes={"role": "baseline"},
        )
    if CspProvider.OCI not in declared_pool_providers:
        for pulse in oci_pool_nodes:
            _add_live_worker_node(
                manifest_nodes,
                manifest_edges,
                existing_ids,
                controller_id,
                node_id=pulse.worker_id,
                provider=CspProvider.OCI,
                transport=LinkTransport.PRIVATE_VCN,
                edge_label="private VCN",
                attributes={"role": "burst"},
            )
    undeclared_other_pools: dict[str, list[NodeTelemetryPulse]] = {}
    for prov_key, prov_nodes in sorted(other_cloud_pools.items()):
        csp = _to_csp_provider(prov_key)
        if csp in declared_pool_providers:
            continue
        undeclared_other_pools[prov_key] = prov_nodes
        for pulse in sorted(prov_nodes, key=lambda n: n.worker_id):
            _add_live_worker_node(
                manifest_nodes,
                manifest_edges,
                existing_ids,
                controller_id,
                node_id=pulse.worker_id,
                provider=csp,
                transport=LinkTransport.TAILSCALE,
                edge_label="Tailscale mesh",
                attributes={"role": "burst"},
            )
    if CspProvider.OCI not in declared_pool_providers or undeclared_other_pools:
        _overlay_provisioning_ghosts(
            manifest_nodes,
            manifest_edges,
            existing_ids,
            controller_id,
            scaling=scaling,
            oci_live_count=len(oci_pool_nodes),
            other_cloud_pools=undeclared_other_pools,
            skip_providers=declared_pool_providers,
        )
    for tier_name, tier_nodes in local_by_tier.items():
        for pulse in sorted(tier_nodes, key=lambda n: n.worker_id):
            _add_live_worker_node(
                manifest_nodes,
                manifest_edges,
                existing_ids,
                controller_id,
                node_id=pulse.worker_id,
                provider=CspProvider.LOCAL,
                transport=LinkTransport.TAILSCALE,
                edge_label="Tailscale",
                attributes={"role": "workstation", "tier": tier_name},
                kind=ComponentKind.WORKSTATION,
            )

    return TopologyManifest(name=name, nodes=manifest_nodes, edges=manifest_edges)


def build_cluster_topology_manifest(
    nodes: list[NodeTelemetryPulse],
    scaling: ClusterScalingSnapshot | None = None,
    *,
    name: str = "live-cluster",
    image_catalog: ImagePointerCatalog | None = None,
    base_manifest: TopologyManifest | None = None,
) -> TopologyManifest:
    """Project live worker telemetry and scaling state into a ``TopologyManifest``.

    Args:
        nodes: Active worker ``NodeTelemetryPulse`` records.
        scaling: Optional ``ClusterScalingSnapshot`` supplying desired pool counts.
        name: Logical manifest name (defaults to ``"live-cluster"``).
        image_catalog: Optional ``ImagePointerCatalog`` keeping regional image
            stores and idle pools enclosed inside their CSP boxes even when
            scaled to zero.
        base_manifest: Optional canonical desired ``TopologyManifest`` (e.g.
            loaded from ``deploy/topologies/oci-gcp.yaml``). When supplied, live
            workers, provisioning ghosts, and pinned images are overlaid directly
            onto it so the YAML remains the single source of truth.

    Returns:
        Typed ``TopologyManifest`` compatible with ``diff_topologies``,
        ``redact_topology_manifest``, and ``render_topology_diagram``.
    """
    if base_manifest is not None:
        return _overlay_live_on_base(
            base_manifest,
            nodes,
            scaling,
            name=name,
            image_catalog=image_catalog,
        )

    baseline_nodes, oci_pool_nodes, other_cloud_pools, local_by_tier = (
        _group_topology_nodes(nodes)
    )
    desired_by_provider = _desired_nodes_by_provider(scaling)
    is_stalled = scaling is not None and scaling.scaling_status == "STALLED"
    ghost_tag = "[STALLED]" if is_stalled else "[PROVISIONING]"

    manifest_nodes: list[TopologyNode] = []
    manifest_edges: list[TopologyEdge] = []
    _append_control_plane(manifest_nodes, manifest_edges)

    for pulse in baseline_nodes:
        _append_worker_node(
            manifest_nodes,
            manifest_edges,
            node_id=pulse.worker_id,
            provider=CspProvider.OCI,
            transport=LinkTransport.LOCAL,
            edge_label="localhost / VCN",
            attributes={"role": "baseline"},
        )

    for pulse in oci_pool_nodes:
        _append_worker_node(
            manifest_nodes,
            manifest_edges,
            node_id=pulse.worker_id,
            provider=CspProvider.OCI,
            transport=LinkTransport.PRIVATE_VCN,
            edge_label="private VCN",
            attributes={"role": "burst"},
        )

    prov_keys = sorted(
        set(other_cloud_pools) | {k for k, v in desired_by_provider.items() if v > 0}
    )
    for prov_key in prov_keys:
        csp = _to_csp_provider(prov_key)
        prov_nodes = sorted(
            other_cloud_pools.get(prov_key, []), key=lambda n: n.worker_id
        )
        live_count = len(oci_pool_nodes) if prov_key == "oci" else len(prov_nodes)
        transport = (
            LinkTransport.PRIVATE_VCN if prov_key == "oci" else LinkTransport.TAILSCALE
        )
        edge_label = "private VCN" if prov_key == "oci" else "Tailscale mesh"

        if prov_key != "oci":
            for pulse in prov_nodes:
                _append_worker_node(
                    manifest_nodes,
                    manifest_edges,
                    node_id=pulse.worker_id,
                    provider=csp,
                    transport=transport,
                    edge_label=edge_label,
                    attributes={"role": "burst"},
                )
                manifest_edges.append(
                    TopologyEdge(
                        source=pulse.worker_id,
                        target="oci-cas",
                        transport=LinkTransport.PUBLIC,
                        label="HTTPS PAR (presigned URL)",
                    )
                )

        missing = max(0, desired_by_provider.get(prov_key, 0) - live_count)
        for idx in range(missing):
            ghost_id = f"{prov_key}-provisioning-{idx + 1}"
            _append_worker_node(
                manifest_nodes,
                manifest_edges,
                node_id=ghost_id,
                provider=csp,
                transport=transport,
                edge_label=edge_label,
                label=f"{ghost_id} {ghost_tag}",
                attributes={"provisioning": True},
            )

    for tier_name, tier_nodes in local_by_tier.items():
        for pulse in sorted(tier_nodes, key=lambda n: n.worker_id):
            _append_worker_node(
                manifest_nodes,
                manifest_edges,
                node_id=pulse.worker_id,
                provider=CspProvider.LOCAL,
                transport=LinkTransport.TAILSCALE,
                edge_label="Tailscale",
                attributes={"role": "workstation", "tier": tier_name},
                kind=ComponentKind.WORKSTATION,
            )

    _append_image_stores_and_idle_pools(manifest_nodes, manifest_edges, image_catalog)
    return TopologyManifest(name=name, nodes=manifest_nodes, edges=manifest_edges)


__all__ = [
    "build_cluster_topology_manifest",
    "image_catalog_to_records",
    "load_default_image_catalog",
    "load_default_topology_manifest",
]
