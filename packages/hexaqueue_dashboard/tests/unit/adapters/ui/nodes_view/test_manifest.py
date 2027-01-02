"""Unit tests for hexaqueue_dashboard.adapters.ui.nodes_view.manifest."""

from datetime import UTC, datetime
from pathlib import Path

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.images import ImagePointerCatalog, PinnedImagePointer
from hexaqueue_core.domain.pool import ClusterScalingSnapshot, InstancePoolState
from hexaqueue_core.domain.topology import (
    redact_topology_manifest,
    render_topology_mermaid,
    validate_topology,
)
from hexaqueue_dashboard.adapters.ui.nodes_view.manifest import (
    build_cluster_topology_manifest,
)
from hexaqueue_worker.domain.telemetry import NodeTelemetryPulse


def _pulse(
    worker_id: str,
    *,
    labels: dict[str, str] | None = None,
    trust_tier: str = "SHARED",
) -> NodeTelemetryPulse:
    return NodeTelemetryPulse(
        worker_id=worker_id,
        timestamp=datetime.now(UTC),
        memory_used_mb=512,
        memory_total_mb=4096,
        scratch_used_mb=128,
        scratch_total_mb=10240,
        labels=labels or {},
        trust_tier=trust_tier,
    )


def test_build_cluster_topology_manifest_projects_live_and_ghosts() -> None:
    """Verify live nodes, CSP ghosts, and local workstations project cleanly."""
    nodes = [
        _pulse("baseline-controller-01", trust_tier="SHARED"),
        _pulse("gcp-worker-1", labels={"provider": "gcp"}),
        _pulse(
            "frank-laptop",
            labels={"workstation": "true", "trust_tier": "PERSONAL"},
            trust_tier="PERSONAL",
        ),
    ]
    scaling = ClusterScalingSnapshot(
        pool_id="oci-pool-1",
        pool_states={
            "oci-pool-1": InstancePoolState(
                pool_id="oci-pool-1",
                provider=CspProvider.OCI,
                min_nodes=0,
                max_nodes=2,
                desired_nodes=0,
                current_nodes=0,
            ),
            "hq-gcp-worker-pool": InstancePoolState(
                pool_id="hq-gcp-worker-pool",
                provider=CspProvider.GCP,
                min_nodes=0,
                max_nodes=2,
                desired_nodes=2,
                current_nodes=1,
            ),
        },
        scaling_status="SCALING_UP",
    )

    manifest = build_cluster_topology_manifest(nodes, scaling=scaling)
    assert validate_topology(manifest) == []

    by_id = {n.id: n for n in manifest.nodes}
    assert by_id["oci-controller"].provider == CspProvider.OCI
    assert by_id["baseline-controller-01"].provider == CspProvider.OCI
    assert by_id["gcp-worker-1"].provider == CspProvider.GCP
    assert by_id["frank-laptop"].provider == CspProvider.LOCAL
    assert by_id["gcp-provisioning-1"].provider == CspProvider.GCP
    assert "[PROVISIONING]" in by_id["gcp-provisioning-1"].label

    adb_sources = {e.source for e in manifest.edges if e.target == "oci-adb"}
    assert adb_sources == {"oci-controller"}
    cas_edges = {
        (e.source, e.target): e.label for e in manifest.edges if e.target == "oci-cas"
    }
    assert ("gcp-worker-1", "oci-cas") in cas_edges
    assert "PAR" in cas_edges[("gcp-worker-1", "oci-cas")]

    redacted = redact_topology_manifest(manifest, allow_csp_details=False)
    mermaid = render_topology_mermaid(redacted)
    assert "frank-laptop" not in mermaid
    assert "hexaqueue_tp" not in mermaid


def test_build_cluster_topology_manifest_includes_gcp_store_and_idle_pool() -> None:
    """Scale-to-zero GCP image store and idle pool stay enclosed in GCP box."""
    catalog = ImagePointerCatalog(
        pointers={
            "gcp:us-west4:worker:amd64": PinnedImagePointer(
                csp=CspProvider.GCP,
                region="us-west4",
                active_image_id="hq-worker-f1cb60b9",
            )
        }
    )
    manifest = build_cluster_topology_manifest([], scaling=None, image_catalog=catalog)
    assert validate_topology(manifest) == []

    by_id = {n.id: n for n in manifest.nodes}
    assert "gcp-us-west4-images" in by_id
    assert by_id["gcp-us-west4-images"].provider == CspProvider.GCP
    assert "hq-worker-f1cb60b9" in by_id["gcp-us-west4-images"].label
    assert "gcp-pool-idle" in by_id
    assert by_id["gcp-pool-idle"].provider == CspProvider.GCP

    pairs = {(e.source, e.target): e for e in manifest.edges}
    assert pairs[("gcp-us-west4-images", "gcp-pool-idle")].label == "pinned image"
    assert pairs[("oci-controller", "gcp-us-west4-images")].label == "manage images"


def test_load_default_topology_and_overlay_live_nodes(tmp_path: Path) -> None:
    """Single-SoT overlay preserves oci-vault, inferred image stores, and live pins."""
    from hexaqueue_dashboard.adapters.ui.nodes_view.manifest import (
        image_catalog_to_records,
        load_default_image_catalog,
        load_default_topology_manifest,
    )

    topo_path = tmp_path / "oci-gcp.yaml"
    topo_path.write_text(
        """name: oci-gcp
version: "1"
defaults:
  environment: prod
nodes:
  - id: oci-controller
    kind: controller
    provider: OCI
    region: us-phoenix-1
    label: Controller (hq-primary-vnic)
    transport: tailscale
  - id: oci-vault
    kind: secret_store
    provider: OCI
    region: us-phoenix-1
    label: OCI Vault (hq-vault)
    transport: private_vcn
  - id: gcp-spillover
    kind: worker_pool
    provider: GCP
    region: us-west4
    zone: us-west4-a
    label: GCP Spillover MIG (AMD64 Spot)
    pool_size: 0
    min_nodes: 0
    max_nodes: 4
    machine_type: e2-standard-4
    spot: true
    transport: tailscale
    attributes:
      arch: amd64
      controller_port: 8000
edges: []
""",
        encoding="utf-8",
    )
    images_path = tmp_path / "worker-images.yaml"
    images_path.write_text(
        """pointers:
  gcp:us-west4:worker:amd64:
    csp: GCP
    region: us-west4
    role: worker
    arch: amd64
    active_image_id: hq-worker-f1cb60b9a639-20261231-185404
  oci:us-phoenix-1:worker:amd64:
    csp: OCI
    region: us-phoenix-1
    role: worker
    arch: amd64
    active_image_id: ocid1.image.oc1.phx.amd64
  oci:us-phoenix-1:worker:arm64:
    csp: OCI
    region: us-phoenix-1
    role: worker
    arch: arm64
    active_image_id: ocid1.image.oc1.phx.arm64
""",
        encoding="utf-8",
    )

    base = load_default_topology_manifest(topo_path)
    assert base is not None
    catalog = load_default_image_catalog(images_path)
    assert catalog is not None

    records = image_catalog_to_records(catalog)
    assert len(records) >= 3
    assert any(r.csp == CspProvider.GCP for r in records)
    assert any(r.csp == CspProvider.OCI for r in records)

    merged = build_cluster_topology_manifest(
        [_pulse("gcp-worker-live", labels={"provider": "gcp"})],
        scaling=ClusterScalingSnapshot(
            pool_states={
                "hq-gcp-worker-pool": InstancePoolState(
                    pool_id="hq-gcp-worker-pool",
                    provider=CspProvider.GCP,
                    min_nodes=0,
                    max_nodes=4,
                    desired_nodes=1,
                    current_nodes=1,
                )
            }
        ),
        base_manifest=base,
        image_catalog=catalog,
    )
    assert validate_topology(merged) == []
    by_id = {n.id: n for n in merged.nodes}
    assert "oci-vault" in by_id
    assert "gcp-us-west4-images" in by_id
    assert "(1 pinned)" in by_id["gcp-us-west4-images"].label
    assert "hq-worker-f1cb60b9a639" not in by_id["gcp-us-west4-images"].label
    assert "[1/1 nodes] (+1 provisioning)" in by_id["gcp-spillover"].label
    assert "gcp-worker-live" not in by_id
    assert "gcp-provisioning-1" not in by_id


def test_overlay_matches_optional_pool_id_and_shows_undeclared_provider(
    tmp_path: Path,
) -> None:
    """Explicit attributes.pool_id matches multi-pool counts; undeclared workers still render."""
    from hexaqueue_dashboard.adapters.ui.nodes_view.manifest import (
        load_default_topology_manifest,
    )

    topo_path = tmp_path / "multi-pool.yaml"
    topo_path.write_text(
        """name: multi-pool
version: "1"
nodes:
  - id: oci-controller
    kind: controller
    provider: OCI
    region: us-phoenix-1
    label: Controller
    transport: tailscale
  - id: oci-a1-pool
    kind: worker_pool
    provider: OCI
    region: us-phoenix-1
    label: OCI A1.Flex Pool
    transport: private_vcn
    attributes:
      pool_id: ocid1.pool.a1
  - id: oci-e5-pool
    kind: worker_pool
    provider: OCI
    region: us-phoenix-1
    label: OCI E5.Flex Pool
    transport: private_vcn
    attributes:
      pool_id: ocid1.pool.e5
edges: []
""",
        encoding="utf-8",
    )
    base = load_default_topology_manifest(topo_path)
    assert base is not None

    merged = build_cluster_topology_manifest(
        [
            _pulse("oci-worker-a1", labels={"provider": "oci"}),
            _pulse("aws-shadow-1", labels={"provider": "aws"}),
        ],
        scaling=ClusterScalingSnapshot(
            scaling_status="STALLED",
            pool_states={
                "ocid1.pool.a1": InstancePoolState(
                    pool_id="ocid1.pool.a1",
                    provider=CspProvider.OCI,
                    min_nodes=0,
                    max_nodes=2,
                    desired_nodes=1,
                    current_nodes=1,
                    ready_nodes=1,
                ),
                "ocid1.pool.e5": InstancePoolState(
                    pool_id="ocid1.pool.e5",
                    provider=CspProvider.OCI,
                    min_nodes=0,
                    max_nodes=2,
                    desired_nodes=1,
                    current_nodes=0,
                    ready_nodes=0,
                ),
            },
        ),
        base_manifest=base,
    )
    by_id = {n.id: n for n in merged.nodes}
    assert "[1/1 nodes]" in by_id["oci-a1-pool"].label
    assert "provisioning" not in by_id["oci-a1-pool"].label
    assert "[0/1 nodes] (+1 stalled)" in by_id["oci-e5-pool"].label
    assert "oci-worker-a1" not in by_id
    assert "aws-shadow-1" in by_id


def test_overlay_matches_multi_pool_by_display_name_without_ocids(
    tmp_path: Path,
) -> None:
    """Multi-pool OCI nodes auto-match InstancePoolState.display_name with zero OCIDs."""
    from hexaqueue_dashboard.adapters.ui.nodes_view.manifest import (
        load_default_topology_manifest,
    )

    topo_path = tmp_path / "oci-display.yaml"
    topo_path.write_text(
        """name: oci-display
version: "1"
nodes:
  - id: oci-controller
    kind: controller
    provider: OCI
    region: us-phoenix-1
    label: Controller
    transport: tailscale
  - id: oci-a1-pool
    kind: worker_pool
    provider: OCI
    region: us-phoenix-1
    label: OCI A1.Flex Pool
    machine_type: VM.Standard.A1.Flex
    transport: private_vcn
  - id: oci-a4-pool
    kind: worker_pool
    provider: OCI
    region: us-phoenix-1
    label: OCI A4.Flex Pool
    machine_type: VM.Standard.A4.Flex
    transport: private_vcn
edges: []
""",
        encoding="utf-8",
    )
    base = load_default_topology_manifest(topo_path)
    assert base is not None

    merged = build_cluster_topology_manifest(
        [],
        scaling=ClusterScalingSnapshot(
            pool_states={
                "ocid1.instancepool.oc1.phx.aaaa1": InstancePoolState(
                    pool_id="ocid1.instancepool.oc1.phx.aaaa1",
                    display_name="hq-worker-pool-a1",
                    provider=CspProvider.OCI,
                    min_nodes=0,
                    max_nodes=2,
                    desired_nodes=1,
                    current_nodes=1,
                    ready_nodes=1,
                ),
                "ocid1.instancepool.oc1.phx.aaaa4": InstancePoolState(
                    pool_id="ocid1.instancepool.oc1.phx.aaaa4",
                    display_name="hq-worker-pool-a4",
                    provider=CspProvider.OCI,
                    min_nodes=0,
                    max_nodes=2,
                    desired_nodes=0,
                    current_nodes=0,
                    ready_nodes=0,
                ),
            }
        ),
        base_manifest=base,
    )
    by_id = {n.id: n for n in merged.nodes}
    assert "[1/1 nodes]" in by_id["oci-a1-pool"].label
    assert "[0/0 nodes]" in by_id["oci-a4-pool"].label


def test_local_workstation_uses_workstation_component_kind() -> None:
    """Local workstations project as ComponentKind.WORKSTATION rather than worker_pool."""
    from hexaqueue_core.domain.topology import ComponentKind

    manifest = build_cluster_topology_manifest(
        [
            _pulse(
                "rjdw-01",
                labels={"workstation": "true", "trust_tier": "PERSONAL"},
                trust_tier="PERSONAL",
            )
        ]
    )
    by_id = {n.id: n for n in manifest.nodes}
    assert by_id["rjdw-01"].kind == ComponentKind.WORKSTATION


def test_build_cluster_topology_manifest_links_store_to_live_gcp_worker() -> None:
    """Active GCP worker links directly from its image store without idle ghost."""
    catalog = ImagePointerCatalog(
        pointers={
            "gcp:us-west4:worker:amd64": PinnedImagePointer(
                csp=CspProvider.GCP,
                region="us-west4",
                active_image_id="hq-worker-f1cb60b9",
            )
        }
    )
    nodes = [
        _pulse("gcp-worker-live", labels={"provider": "gcp", "role": "burst"}),
    ]
    manifest = build_cluster_topology_manifest(
        nodes, scaling=None, image_catalog=catalog
    )
    by_id = {n.id: n for n in manifest.nodes}
    assert "gcp-pool-idle" not in by_id
    pairs = {(e.source, e.target): e for e in manifest.edges}
    assert pairs[("gcp-us-west4-images", "gcp-worker-live")].label == "pinned image"
