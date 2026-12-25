"""Pool-scoped fair-share accounting and dispatch ranking for hexaqueue-server.

Notes/Architectural Intent:
    Provides the single source of truth shared between read-only fair-share
    reporting (``GET /v1/fairshare``) and active dispatch enforcement
    (``POST /v1/jobs/lease``). Preserves pool isolation:
    - ``PERSONAL`` worker jobs incur zero fair-share cost.
    - ``TEAM`` jobs nest under ``team:<id>`` (``root -> team:<id> -> team:<id>:<owner>``).
    - ``SHARED`` jobs attach directly under ``root``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from hexaqueue_core.domain.fairshare import FairShareNode, FairShareTree
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState

_FAIRSHARE_PRIORITY_WEIGHT = 10.0


def _extract_tag_value(job: object, prefix: str) -> str | None:
    """Return the first stripped tag value matching ``prefix`` on ``job``."""
    tags = getattr(job, "tags", None)
    if not tags:
        return None
    for tag in tags:
        if isinstance(tag, str) and tag.startswith(prefix):
            value = tag[len(prefix) :].strip()
            if value:
                return value
    return None


def _extract_owner(job: object) -> str:
    """Extract normalized job owner identifier."""
    owner = getattr(job, "owner", None) or getattr(job, "user_id", None)
    cleaned = str(owner or "default").strip() or "default"
    return "default" if cleaned == "root" else cleaned


def _job_trust_tier(job: object) -> str:
    """Extract uppercase trust tier from tags or job attribute."""
    raw = _extract_tag_value(job, "trust_tier:") or str(
        getattr(job, "trust_tier", "") or ""
    )
    return raw.strip().upper()


def _job_team_id(job: object) -> str | None:
    """Extract optional team identifier from tags or job attribute."""
    return _extract_tag_value(job, "team:") or (
        str(getattr(job, "team_id", "") or "").strip() or None
    )


def ensure_fairshare_node(
    tree: FairShareTree,
    raw_owner: str | None,
    *,
    parent_id: str = "root",
) -> str:
    """Ensure owner (and optional parent team node) exists in ``tree``.

    Args:
        tree: Target ``FairShareTree`` instance.
        raw_owner: Owner/principal identifier (defaults to ``"default"``).
        parent_id: Parent account node ID (``"root"`` or ``"team:<id>"``).

    Returns:
        Qualified fair-share node identifier in ``tree``.
    """
    owner = (raw_owner or "default").strip() or "default"
    if owner == "root":
        owner = "default"
    node_id = owner if parent_id == "root" else f"{parent_id}:{owner}"
    if parent_id != "root" and tree.get_node(parent_id) is None:
        tree.add_node(FairShareNode(id=parent_id, parent_id="root", shares=1.0))
    if tree.get_node(node_id) is None:
        tree.add_node(FairShareNode(id=node_id, parent_id=parent_id, shares=1.0))
    return node_id


def fairshare_usage_timestamp(job: object, now: float) -> float:
    """Return bounded timestamp for recording job usage in a fair-share tree.

    Args:
        job: Job specification or record.
        now: Current Unix epoch timestamp in seconds.

    Returns:
        Unix timestamp bounded at ``now``.
    """
    state = getattr(getattr(job, "status", None), "state", None)
    if state in (JobState.DONE, JobState.CLEANUP):
        updated_at = getattr(job, "updated_at", None)
        if updated_at is not None and hasattr(updated_at, "timestamp"):
            return min(float(updated_at.timestamp()), now)
    return now


def _resolve_account_id(job: object, tree: FairShareTree) -> str:
    """Resolve and ensure the fair-share account node for ``job``."""
    team_id = _job_team_id(job)
    parent_id = f"team:{team_id}" if team_id else "root"
    return ensure_fairshare_node(tree, _extract_owner(job), parent_id=parent_id)


def build_pool_scoped_fairshare_tree(
    jobs: Iterable[object],
    *,
    now: float,
) -> FairShareTree:
    """Construct a pool-scoped ``FairShareTree`` from cluster jobs.

    Args:
        jobs: Iterable of cluster jobs (historical and active).
        now: Current Unix epoch timestamp used for bounded usage decay.

    Returns:
        Populated ``FairShareTree`` with ``PERSONAL`` jobs excluded from cost.
    """
    tree = FairShareTree()
    tree.add_node(FairShareNode(id="default", parent_id="root", shares=1.0))

    for job in jobs:
        if _job_trust_tier(job) == "PERSONAL":
            continue
        account_id = _resolve_account_id(job, tree)
        cpus = max(
            float(getattr(getattr(job, "resources", None), "cpus", 1.0) or 1.0),
            1.0,
        )
        tree.record_usage(account_id, cpus, fairshare_usage_timestamp(job, now))
    return tree


def rank_pending_jobs_by_fairshare(
    jobs: Sequence[JobSpec],
    *,
    now: float,
    task_names: Sequence[str] | None = None,
    fairshare_weight: float = _FAIRSHARE_PRIORITY_WEIGHT,
) -> list[JobSpec]:
    """Return pending jobs ordered by fair-share-adjusted dispatch priority.

    Args:
        jobs: All cluster jobs (historical usage + pending candidates).
        now: Current Unix epoch timestamp in seconds.
        task_names: Optional allowlist of job names eligible for lease.
        fairshare_weight: Multiplier converting fair-share factor ``[0, 1]``
            into priority points.

    Returns:
        Pending eligible ``JobSpec`` instances ordered highest-priority first,
        breaking ties by oldest ``created_at`` then ``id``.
    """
    allowed = set(task_names) if task_names else None
    candidates = [
        j
        for j in jobs
        if j.status.state == JobState.PENDING and (allowed is None or j.name in allowed)
    ]
    if not candidates:
        return []

    tree = build_pool_scoped_fairshare_tree(jobs, now=now)

    def _sort_key(job: JobSpec) -> tuple[float, float, str]:
        if _job_trust_tier(job) == "PERSONAL":
            factor = 1.0
        else:
            account_id = _resolve_account_id(job, tree)
            factor = tree.compute_fairshare_factor(account_id, now)
        effective_score = float(job.priority) + fairshare_weight * factor
        return (-effective_score, job.created_at.timestamp(), job.id)

    return sorted(candidates, key=_sort_key)


__all__ = [
    "build_pool_scoped_fairshare_tree",
    "ensure_fairshare_node",
    "fairshare_usage_timestamp",
    "rank_pending_jobs_by_fairshare",
]
