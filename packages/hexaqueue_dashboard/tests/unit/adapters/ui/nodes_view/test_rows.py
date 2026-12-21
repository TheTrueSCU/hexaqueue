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
