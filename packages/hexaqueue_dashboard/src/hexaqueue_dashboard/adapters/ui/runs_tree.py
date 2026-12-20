"""Expandable Runs & nested hexaflow DAG tree view.

Notes/Architectural Intent:
    Builds hierarchical `ui.tree` nodes from `RunStatusReport.dependencies`
    and leaf `JobSpec` records, wiring selection directly into the unified
    inspection drawer without deep page navigation.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from hexastack_auth.domain.models import Identity
from hexastack_cqrs.infra.pipeline import ExecutionPipeline
from nicegui import ui

from hexaqueue_core.domain.job import JobSpec
from hexaqueue_dashboard.adapters.ui.inspection_drawer import (
    open_group_inspection_drawer,
    open_job_inspection_drawer,
    open_run_inspection_drawer,
)
from hexaqueue_dashboard.adapters.ui.state import (
    DrawerUIState,
    FilterUIState,
    RunsTreeUIState,
)
from hexaqueue_dashboard.adapters.ui.status import (
    STATUS_BADGE_COLORS,
    matches_status_filter,
    resolve_group_display_status,
    resolve_job_display_status,
    resolve_run_display_status,
)
from hexaqueue_server.domain.models import RunStatusReport


def build_dag_job_subtree(
    job: JobSpec,
    jobs_by_id: dict[str, JobSpec],
    children_map: dict[str, list[str]],
    visited: set[str],
) -> dict[str, object]:
    """Build a nested tree node for a job and its downstream DAG dependents.

    Args:
        job: Root or intermediate JobSpec node.
        jobs_by_id: Mapping of job_id -> JobSpec for the run.
        children_map: Adjacency mapping of parent_job_id -> child_job_ids.
        visited: Cycle-guard set of visited job IDs.

    Returns:
        NiceGUI ``ui.tree`` node dictionary.
    """
    visited.add(job.id)
    display_status = resolve_job_display_status(job)
    worker_suffix = f" · {job.assigned_worker_id}" if job.assigned_worker_id else ""
    node: dict[str, object] = {
        "id": f"job:{job.id}",
        "label": f"{job.name} ({job.id}){worker_suffix}",
        "status": display_status,
        "badge_bg": STATUS_BADGE_COLORS.get(display_status, "#374151"),
        "kind": "job",
        "job_id": job.id,
        "run_id": job.run_id,
    }
    child_nodes: list[dict[str, object]] = []
    for child_id in children_map.get(job.id, []):
        if child_id not in visited and child_id in jobs_by_id:
            child_nodes.append(
                build_dag_job_subtree(
                    jobs_by_id[child_id], jobs_by_id, children_map, visited
                )
            )
    if child_nodes:
        node["children"] = child_nodes
    return node


@dataclass
class _GroupTrieNode:
    """Internal prefix trie node grouping jobs sharing a ``group_path`` prefix."""

    segment: str
    prefix: tuple[str, ...]
    direct_jobs: list[JobSpec] = field(default_factory=list)
    children: dict[str, _GroupTrieNode] = field(default_factory=dict)


def _build_bucket_job_subtrees(
    bucket_jobs: list[JobSpec],
    dependencies: dict[str, list[str]],
) -> list[dict[str, object]]:
    """Build DAG-nested job tree nodes scoped to one group or root bucket."""
    jobs_by_id = {job.id: job for job in bucket_jobs}
    children_map: dict[str, list[str]] = {}
    for child_id, parents in dependencies.items():
        if child_id not in jobs_by_id:
            continue
        for parent_id in parents:
            if parent_id in jobs_by_id:
                children_map.setdefault(parent_id, []).append(child_id)

    has_intra_parent = {
        child_id
        for child_id, parents in dependencies.items()
        if any(parent_id in jobs_by_id for parent_id in parents)
    }
    root_jobs = [
        job for job in bucket_jobs if job.id not in has_intra_parent
    ] or bucket_jobs
    visited: set[str] = set()
    subtrees = [
        build_dag_job_subtree(job, jobs_by_id, children_map, visited)
        for job in root_jobs
    ]
    for job in bucket_jobs:
        if job.id not in visited:
            subtrees.append(
                build_dag_job_subtree(job, jobs_by_id, children_map, visited)
            )
    return subtrees


def _collect_group_subtree_jobs(node: _GroupTrieNode) -> list[JobSpec]:
    """Collect all jobs in a group trie node and its nested child groups."""
    collected = list(node.direct_jobs)
    for child in node.children.values():
        collected.extend(_collect_group_subtree_jobs(child))
    return collected


_PREFIX_TOKEN_RE = re.compile(r"[^-_]+")


@dataclass
class _PrefixTrieNode:
    """Internal compressed token-trie node for delimiter-aware prefix grouping."""

    token: str
    prefix: str
    jobs: list[JobSpec] = field(default_factory=list)
    children: dict[str, _PrefixTrieNode] = field(default_factory=dict)


def _tokenize_delimiter_prefix(name: str) -> list[tuple[str, str]]:
    """Split job name into ``(token, cumulative_prefix)`` pairs at ``-``/``_`` boundaries."""
    return [
        (match.group(0), name[: match.end()])
        for match in _PREFIX_TOKEN_RE.finditer(name)
    ]


def _collect_prefix_jobs(node: _PrefixTrieNode) -> list[JobSpec]:
    """Collect all jobs under a prefix trie node."""
    collected = list(node.jobs)
    for child in node.children.values():
        collected.extend(_collect_prefix_jobs(child))
    return collected


def _compress_prefix_node(node: _PrefixTrieNode) -> _PrefixTrieNode:
    """Collapse single-child chains that have no direct jobs at the parent."""
    current = node
    while not current.jobs and len(current.children) == 1:
        current = next(iter(current.children.values()))
    current.children = {
        k: _compress_prefix_node(v) for k, v in current.children.items()
    }
    return current


def _render_prefix_trie_children(
    run_id: str,
    node: _PrefixTrieNode,
    dependencies: dict[str, list[str]],
    parent_group_str: str,
    *,
    is_root: bool,
) -> list[dict[str, object]]:
    """Render compressed prefix trie nodes into tree group and leaf job nodes."""
    if is_root:
        nodes: list[dict[str, object]] = []
        singleton_jobs = list(node.jobs)
        for child in node.children.values():
            child_jobs = _collect_prefix_jobs(child)
            if len(child_jobs) >= 2:
                nodes.extend(
                    _render_prefix_trie_children(
                        run_id, child, dependencies, parent_group_str, is_root=False
                    )
                )
            else:
                singleton_jobs.extend(child_jobs)
        nodes.extend(_build_bucket_job_subtrees(singleton_jobs, dependencies))
        return nodes

    subtree_jobs = _collect_prefix_jobs(node)
    if len(subtree_jobs) < 2:
        return _build_bucket_job_subtrees(subtree_jobs, dependencies)

    group_children: list[dict[str, object]] = []
    leaf_jobs = list(node.jobs)
    for child in node.children.values():
        child_jobs = _collect_prefix_jobs(child)
        if len(child_jobs) >= 2:
            group_children.extend(
                _render_prefix_trie_children(
                    run_id, child, dependencies, parent_group_str, is_root=False
                )
            )
        else:
            leaf_jobs.extend(child_jobs)

    group_status = resolve_group_display_status(subtree_jobs)
    completed_count = sum(
        1
        for job in subtree_jobs
        if resolve_job_display_status(job) in {"COMPLETED", "SUCCEEDED"}
    )
    leaf_nodes = _build_bucket_job_subtrees(leaf_jobs, dependencies)
    return [
        {
            "id": f"prefix:{run_id}:{parent_group_str}::{node.prefix}",
            "label": f"{node.prefix} — {completed_count}/{len(subtree_jobs)} jobs",
            "status": group_status,
            "badge_bg": STATUS_BADGE_COLORS.get(group_status, "#374151"),
            "kind": "group",
            "auto_grouped": True,
            "run_id": run_id,
            "prefix_label": node.prefix,
            "job_ids": [j.id for j in subtree_jobs],
            "total_jobs": len(subtree_jobs),
            "completed_jobs": completed_count,
            "children": [*group_children, *leaf_nodes],
        }
    ]


def _build_prefix_grouped_nodes(
    run_id: str,
    bucket_jobs: list[JobSpec],
    dependencies: dict[str, list[str]],
    *,
    parent_group_str: str = "",
    auto_group_prefixes: bool = True,
) -> list[dict[str, object]]:
    """Group sibling jobs by common ``-``/``_`` prefixes when >= 2 siblings match."""
    if not auto_group_prefixes or len(bucket_jobs) < 2:
        return _build_bucket_job_subtrees(bucket_jobs, dependencies)

    root = _PrefixTrieNode(token="", prefix="")
    for job in bucket_jobs:
        tokens = _tokenize_delimiter_prefix(job.name)
        if not tokens:
            root.jobs.append(job)
            continue
        cursor = root
        for token, cum_prefix in tokens:
            if token not in cursor.children:
                cursor.children[token] = _PrefixTrieNode(token=token, prefix=cum_prefix)
            cursor = cursor.children[token]
        cursor.jobs.append(job)

    root.children = {k: _compress_prefix_node(v) for k, v in root.children.items()}
    return _render_prefix_trie_children(
        run_id, root, dependencies, parent_group_str, is_root=True
    )


def _build_group_tree_node(
    run_id: str,
    trie_node: _GroupTrieNode,
    dependencies: dict[str, list[str]],
    *,
    auto_group_prefixes: bool = True,
) -> dict[str, object]:
    """Convert a group trie node recursively into a NiceGUI ``ui.tree`` dictionary."""
    subtree_jobs = _collect_group_subtree_jobs(trie_node)
    group_status = resolve_group_display_status(subtree_jobs)
    completed_count = sum(
        1
        for job in subtree_jobs
        if resolve_job_display_status(job) in {"COMPLETED", "SUCCEEDED"}
    )
    child_group_nodes = [
        _build_group_tree_node(
            run_id,
            child_trie,
            dependencies,
            auto_group_prefixes=auto_group_prefixes,
        )
        for child_trie in trie_node.children.values()
    ]
    group_path_str = "/".join(trie_node.prefix)
    direct_job_nodes = _build_bucket_job_subtrees(trie_node.direct_jobs, dependencies)
    return {
        "id": f"group:{run_id}:{group_path_str}",
        "label": f"{trie_node.segment} — {completed_count}/{len(subtree_jobs)} jobs",
        "status": group_status,
        "badge_bg": STATUS_BADGE_COLORS.get(group_status, "#374151"),
        "kind": "group",
        "run_id": run_id,
        "group_path": trie_node.prefix,
        "group_path_str": group_path_str,
        "total_jobs": len(subtree_jobs),
        "completed_jobs": completed_count,
        "children": [*child_group_nodes, *direct_job_nodes],
    }


def build_single_run_tree_node(
    run: RunStatusReport,
    run_jobs: list[JobSpec],
    *,
    auto_group_prefixes: bool = True,
) -> dict[str, object]:
    """Build a single Run tree node with hierarchical groups and nested DAG jobs.

    Args:
        run: Aggregated RunStatusReport.
        run_jobs: Jobs belonging to ``run``.
        auto_group_prefixes: Whether to group ungrouped siblings by common ``-``/``_``
            prefixes when ``>= 2`` jobs match. Explicit ``job.group_path`` always
            takes priority.

    Returns:
        NiceGUI ``ui.tree`` root node dictionary.
    """
    run_status = resolve_run_display_status(run)
    root_jobs: list[JobSpec] = []
    top_groups: dict[str, _GroupTrieNode] = {}

    for job in run_jobs:
        if not job.group_path:
            root_jobs.append(job)
            continue
        cursor = top_groups
        prefix_accum: tuple[str, ...] = ()
        current_node: _GroupTrieNode | None = None
        for segment in job.group_path:
            prefix_accum = (*prefix_accum, segment)
            if segment not in cursor:
                cursor[segment] = _GroupTrieNode(segment=segment, prefix=prefix_accum)
            current_node = cursor[segment]
            cursor = current_node.children
        if current_node is not None:
            current_node.direct_jobs.append(job)

    group_children = [
        _build_group_tree_node(
            run.run_id,
            trie_node,
            run.dependencies,
            auto_group_prefixes=auto_group_prefixes,
        )
        for trie_node in top_groups.values()
    ]
    root_job_children = _build_prefix_grouped_nodes(
        run.run_id,
        root_jobs,
        run.dependencies,
        auto_group_prefixes=auto_group_prefixes,
    )

    run_label = f"{run.name or run.run_id} [{run.owner}] — {run.completed_jobs}/{run.total_jobs} jobs"
    return {
        "id": f"run:{run.run_id}",
        "label": run_label,
        "status": run_status,
        "badge_bg": STATUS_BADGE_COLORS.get(run_status, "#374151"),
        "kind": "run",
        "run_id": run.run_id,
        "owner": run.owner,
        "children": [*group_children, *root_job_children],
    }


def build_run_tree_nodes(
    runs: list[RunStatusReport],
    jobs: list[JobSpec],
    *,
    search_text: str = "",
    status_filter: str = "ALL",
    owner_filter: str = "ALL",
    auto_group_prefixes: bool = True,
) -> list[dict[str, object]]:
    """Build hierarchical ui.tree nodes for runs, groups, and nested hexaflow DAG jobs.

    Args:
        runs: List of RunStatusReport instances.
        jobs: List of JobSpec instances across runs.
        search_text: Optional search substring matched against run ID, name, owner, or group paths.
        status_filter: Display status filter or ``ALL``.
        owner_filter: Exact owner identifier or ``ALL``.
        auto_group_prefixes: Whether to group ungrouped siblings by common ``-``/``_``
            prefixes when ``>= 2`` jobs match.

    Returns:
        List of NiceGUI ``ui.tree`` root node dictionaries.
    """
    needle = search_text.strip().casefold()
    target_status = status_filter.strip().upper()
    target_owner = owner_filter.strip()
    jobs_by_run: dict[str, list[JobSpec]] = {}
    for job in jobs:
        jobs_by_run.setdefault(job.run_id, []).append(job)

    tree_nodes: list[dict[str, object]] = []
    for run in runs:
        if target_owner and target_owner.upper() != "ALL" and run.owner != target_owner:
            continue
        run_status = resolve_run_display_status(run)
        if not matches_status_filter(run_status, target_status):
            continue
        run_jobs = jobs_by_run.get(run.run_id, [])
        group_haystack = " ".join(
            "/".join(job.group_path) for job in run_jobs if job.group_path
        )
        if (
            needle
            and needle
            not in f"{run.run_id} {run.name or ''} {run.owner} {group_haystack}".casefold()
        ):
            continue
        tree_nodes.append(
            build_single_run_tree_node(
                run,
                run_jobs,
                auto_group_prefixes=auto_group_prefixes,
            )
        )
    return tree_nodes


async def _handle_prefix_node_selection(
    node_key: str,
    pipeline: ExecutionPipeline,
    identity: Identity,
    runs_by_id: dict[str, RunStatusReport],
    jobs: list[JobSpec],
    *,
    on_mutated: Callable[[], Awaitable[None]] | None,
    on_filter_run: Callable[[str], None] | None,
    resolved_host: Any,
    drawer_state: DrawerUIState | None,
) -> None:
    """Open group inspection drawer for an auto-grouped prefix node."""
    target = node_key.split(":", 1)[1]
    run_id, _, rest = target.partition(":")
    parent_str, _, prefix_label = rest.partition("::")
    run_report = runs_by_id.get(run_id)
    parent_path = tuple(parent_str.split("/")) if parent_str else ()
    if run_report is None or not prefix_label:
        return
    scoped_jobs = [
        j
        for j in jobs
        if j.run_id == run_id
        and j.group_path == parent_path
        and j.name.startswith(prefix_label)
    ]
    await open_group_inspection_drawer(
        pipeline,
        identity,
        run_report,
        (*parent_path, prefix_label),
        jobs,
        group_jobs_override=scoped_jobs,
        on_mutated=on_mutated,
        on_filter_run=on_filter_run,
        drawer_host=resolved_host,
        drawer_state=drawer_state,
    )


def _build_tree_selection_handler(
    pipeline: ExecutionPipeline,
    identity: Identity,
    runs: list[RunStatusReport],
    jobs: list[JobSpec],
    *,
    on_mutated: Callable[[], Awaitable[None]] | None,
    on_filter_run: Callable[[str], None] | None,
    resolved_host: Any,
    drawer_state: DrawerUIState | None,
) -> Callable[[object], Awaitable[None]]:
    """Build async tree-node selection handler opening Run, Group, or Job drawers."""
    runs_by_id = {r.run_id: r for r in runs}
    jobs_by_id = {j.id: j for j in jobs}

    async def _on_select_tree_node(ev: object) -> None:
        node_key = str(getattr(ev, "value", "") or "")
        if node_key.startswith("run:"):
            run_report = runs_by_id.get(node_key.split(":", 1)[1])
            if run_report is not None:
                await open_run_inspection_drawer(
                    pipeline,
                    identity,
                    run_report,
                    jobs,
                    on_mutated=on_mutated,
                    on_filter_run=on_filter_run,
                    drawer_host=resolved_host,
                    drawer_state=drawer_state,
                )
        elif node_key.startswith("group:"):
            target = node_key.split(":", 1)[1]
            run_id, _, group_str = target.partition(":")
            run_report = runs_by_id.get(run_id)
            group_path = tuple(group_str.split("/")) if group_str else ()
            if run_report is not None and group_path:
                await open_group_inspection_drawer(
                    pipeline,
                    identity,
                    run_report,
                    group_path,
                    jobs,
                    on_mutated=on_mutated,
                    on_filter_run=on_filter_run,
                    drawer_host=resolved_host,
                    drawer_state=drawer_state,
                )
        elif node_key.startswith("prefix:"):
            await _handle_prefix_node_selection(
                node_key,
                pipeline,
                identity,
                runs_by_id,
                jobs,
                on_mutated=on_mutated,
                on_filter_run=on_filter_run,
                resolved_host=resolved_host,
                drawer_state=drawer_state,
            )
        elif node_key.startswith("job:"):
            job = jobs_by_id.get(node_key.split(":", 1)[1])
            if job is not None:
                await open_job_inspection_drawer(
                    pipeline,
                    identity,
                    job,
                    run_report=runs_by_id.get(job.run_id),
                    all_jobs=jobs,
                    on_mutated=on_mutated,
                    on_filter_run=on_filter_run,
                    drawer_host=resolved_host,
                    drawer_state=drawer_state,
                )

    return _on_select_tree_node


def render_runs_section(
    pipeline: ExecutionPipeline,
    identity: Identity,
    runs: list[RunStatusReport],
    jobs: list[JobSpec],
    *,
    filter_state: dict[str, str] | None = None,
    expanded_nodes: set[str] | None = None,
    on_mutated: Callable[[], Awaitable[None]] | None = None,
    on_filter_run: Callable[[str], None] | None = None,
    on_refresh: Callable[[], None] | None = None,
    show_heading: bool = True,
    drawer_host: Any = None,
    filters: FilterUIState | None = None,
    tree_state: RunsTreeUIState | None = None,
    drawer_state: DrawerUIState | None = None,
) -> None:
    """Render expandable Runs & nested DAG tree view.

    Args:
        pipeline: Shared CQRS ExecutionPipeline.
        identity: Verified caller Identity.
        runs: List of RunStatusReport instances.
        jobs: List of JobSpec instances.
        filter_state: Optional mutable dict persisting search/status filter values.
        expanded_nodes: Optional mutable set persisting expanded tree node IDs.
        on_mutated: Optional async callback invoked after lifecycle mutations.
        on_filter_run: Optional callback to filter the jobs table to a run ID.
        on_refresh: Optional callback to refresh the view when loading more runs.
        show_heading: Whether to render the section heading above the tree.
        drawer_host: Optional persistent NiceGUI container for slide-over drawers.
        filters: Optional component-scoped FilterUIState.
        tree_state: Optional component-scoped RunsTreeUIState.
        drawer_state: Optional component-scoped DrawerUIState.
    """
    active_filters = (
        filters.as_dict()
        if filters is not None
        else (filter_state or {"search": "", "status": "ALL"})
    )
    resolved_expanded = (
        tree_state.expanded_nodes if tree_state is not None else expanded_nodes
    )
    resolved_host = drawer_state.host if drawer_state is not None else drawer_host
    if show_heading:
        ui.label("Runs & DAG Tree").classes("text-lg font-semibold mt-4")
    nodes = build_run_tree_nodes(
        sorted(runs, key=lambda r: r.created_at, reverse=True),
        jobs,
        search_text=active_filters.get("search", ""),
        status_filter=active_filters.get("status", "ALL"),
        owner_filter=active_filters.get("owner", "ALL"),
        auto_group_prefixes=(
            tree_state.auto_group_prefixes if tree_state is not None else True
        ),
    )
    if not nodes:
        ui.label("No matching runs.").classes("text-slate-300 text-sm")
        return

    window_limit = tree_state.history_limit if tree_state is not None else len(nodes)
    visible_nodes = nodes[:window_limit]

    on_select_tree_node = _build_tree_selection_handler(
        pipeline,
        identity,
        runs,
        jobs,
        on_mutated=on_mutated,
        on_filter_run=on_filter_run,
        resolved_host=resolved_host,
        drawer_state=drawer_state,
    )

    def _on_expand_tree_nodes(ev: object) -> None:
        if resolved_expanded is None:
            return
        expanded_vals = getattr(ev, "value", None) or []
        resolved_expanded.clear()
        resolved_expanded.update(str(k) for k in expanded_vals)

    tree = ui.tree(
        visible_nodes,
        label_key="label",
        node_key="id",
        on_select=on_select_tree_node,
        on_expand=_on_expand_tree_nodes,
    ).classes("w-full border rounded p-2 mt-1")
    if resolved_expanded:
        tree.expand(list(resolved_expanded))
    if tree_state is not None and len(nodes) > len(visible_nodes):

        def _load_more_runs() -> None:
            tree_state.history_limit += 50
            if on_refresh is not None:
                on_refresh()

        ui.button(
            f"Load More Runs (+50) — showing {len(visible_nodes)} of {len(nodes)}",
            on_click=_load_more_runs,
            icon="expand_more",
        ).props('size="sm" color="primary" aria-label="Load more runs"').classes("mt-2")
    tree.add_slot(
        "default-header",
        """
        <div class="row items-center q-gutter-sm">
            <q-badge
                :style="{ backgroundColor: props.node.badge_bg, color: '#ffffff', fontWeight: 700 }"
                class="px-2 py-0.5 text-xs rounded"
            >
                {{ props.node.status }}
            </q-badge>
            <span class="font-mono text-sm">{{ props.node.label }}</span>
        </div>
        """,
    )


__all__ = [
    "build_dag_job_subtree",
    "build_run_tree_nodes",
    "build_single_run_tree_node",
    "render_runs_section",
]
