"""Unit tests for nodes_view row builders."""

from types import SimpleNamespace
from typing import Any

from hexaqueue_dashboard.adapters.ui.nodes_view.rows import (
    build_node_rows,
    filter_nodes_for_identity,
)


def test_build_node_rows_empty() -> None:
    """Verify build_node_rows returns empty list for no nodes."""
    assert build_node_rows([], []) == []


def test_filter_nodes_for_identity_admin_vs_user() -> None:
    """Verify admins see all nodes while users only see own PERSONAL and matching TEAM nodes."""
    nodes: Any = [
        SimpleNamespace(
            worker_id="alice-01",
            trust_tier="PERSONAL",
            owner_id="alice",
            team_id=None,
            labels={},
        ),
        SimpleNamespace(
            worker_id="bob-01",
            trust_tier="PERSONAL",
            owner_id="bob",
            team_id=None,
            labels={},
        ),
        SimpleNamespace(
            worker_id="team-ml-01",
            trust_tier="TEAM",
            owner_id="admin",
            team_id="ml",
            labels={},
        ),
        SimpleNamespace(
            worker_id="team-ops-01",
            trust_tier="TEAM",
            owner_id="admin",
            team_id="ops",
            labels={},
        ),
        SimpleNamespace(
            worker_id="shared-01",
            trust_tier="SHARED",
            owner_id="admin",
            team_id=None,
            labels={},
        ),
        SimpleNamespace(
            worker_id="oci-burst-1",
            trust_tier=None,
            owner_id=None,
            team_id=None,
            labels={},
        ),
    ]

    admin_id = SimpleNamespace(user_id="root", roles=("admin",), teams=())
    alice_id = SimpleNamespace(user_id="alice", roles=("user",), teams=("ml",))

    admin_ids = [n.worker_id for n in filter_nodes_for_identity(nodes, admin_id)]
    assert admin_ids == [
        "alice-01",
        "bob-01",
        "team-ml-01",
        "team-ops-01",
        "shared-01",
        "oci-burst-1",
    ]

    alice_ids = [n.worker_id for n in filter_nodes_for_identity(nodes, alice_id)]
    assert alice_ids == ["alice-01", "team-ml-01"]


def test_build_burst_pool_rows_respects_show_csp_details() -> None:
    """Pool label shows display_name by default and native OCID/tags when enabled."""
    from hexaqueue_core.domain.config import CspProvider
    from hexaqueue_core.domain.pool import ClusterScalingSnapshot, InstancePoolState
    from hexaqueue_dashboard.adapters.ui.nodes_view.rows import build_burst_pool_rows

    pool_id = "ocid1.instancepool.oc1.phx.aaaaaaaanrsntnef3gyouosagtedgyjj25h6oyr2cmuufzjsw7h3xaiapi5q"
    scaling = ClusterScalingSnapshot(
        pool_states={
            pool_id: InstancePoolState(
                pool_id=pool_id,
                display_name="hq-worker-pool-a1",
                provider=CspProvider.OCI,
                min_nodes=0,
                max_nodes=2,
                desired_nodes=1,
                current_nodes=1,
                ready_nodes=1,
                capability_tags=frozenset({"Oracle-Tags"}),
            )
        }
    )
    redacted_rows = build_burst_pool_rows(scaling, show_csp_details=False)
    assert redacted_rows[0]["pool_label"] == "hq-worker-pool-a1"

    native_rows = build_burst_pool_rows(scaling, show_csp_details=True)
    assert "ocid1.instancepo…xaiapi5q" in str(native_rows[0]["pool_label"])
    assert "Oracle-Tags" in str(native_rows[0]["pool_label"])
