"""Unit tests for the Collateral & Quarantine dashboard view."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from hexastack_auth.domain.models import Identity

from hexaqueue_core.domain.collateral import (
    CollateralBundle,
    CollateralGcSettingsStatus,
    CollateralKind,
    CollateralState,
    CollateralTier,
)
from hexaqueue_core.domain.cqrs import (
    DeleteCollateralCommand,
    GetCollateralGcConfigQuery,
    ListCollateralQuery,
    PromoteCollateralCommand,
    UpdateCollateralGcConfigCommand,
)
from hexaqueue_core.domain.job import JobSpec
from hexaqueue_core.domain.lifecycle import JobState, JobStatus
from hexaqueue_core.domain.node import ComputeNodeProfile
from hexaqueue_dashboard.adapters.ui import collateral_view as col_mod
from hexaqueue_dashboard.adapters.ui.collateral_view import board as _col_board
from hexaqueue_dashboard.adapters.ui.collateral_view import dialogs as _col_dialogs


def _make_bundle(
    bundle_id: str,
    *,
    owner: str = "alice",
    tier: CollateralTier = CollateralTier.TEMPORARY,
    state: CollateralState = CollateralState.APPROVED,
    sha256: str = "a" * 64,
    ttl_seconds: int | None = None,
    quarantine_reason: str | None = None,
) -> CollateralBundle:
    active_uri = (
        f"/tmp/active/{bundle_id}" if state == CollateralState.APPROVED else None
    )
    return CollateralBundle(
        id=bundle_id,
        job_id="job-1",
        owner=owner,
        filename=f"{bundle_id}.tar.gz",
        size_bytes=4096,
        sha256_checksum=sha256,
        kind=CollateralKind.DATASET,
        tier=tier,
        state=state,
        staging_uri=f"/tmp/staging/{bundle_id}",
        active_uri=active_uri,
        quarantine_reason=quarantine_reason,
        ttl_seconds=ttl_seconds,
        last_accessed_at=datetime(2026, 11, 18, 12, 0, tzinfo=UTC),
    )


def test_collateral_row_helpers_and_rbac() -> None:
    """Verify auto-removal formatting, worker cache cross-ref, and RBAC row shaping."""
    t0 = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
    b_perm = _make_bundle("col-perm", tier=CollateralTier.PERMANENT)
    b_ttl = _make_bundle("col-ttl", ttl_seconds=3600, sha256="b" * 64)
    b_quar = _make_bundle(
        "col-quar",
        state=CollateralState.QUARANTINED,
        quarantine_reason="YARA match: SuspiciousMacro",
        sha256="c" * 64,
    )

    perm_disp = col_mod.compute_auto_removal_display(b_perm)
    assert perm_disp == "Never (Permanent)"

    ttl_disp = col_mod.compute_auto_removal_display(b_ttl)
    expected_ttl = (t0 + timedelta(seconds=3600)).strftime("%Y-%m-%d %H:%M UTC")
    assert ttl_disp == expected_ttl

    lru_disp = col_mod.compute_auto_removal_display(b_quar)
    assert lru_disp == "LRU / Default TTL"

    nodes = [
        ComputeNodeProfile(
            node_id="worker-1",
            cached_collateral_hashes=frozenset({"b" * 64}),
        ),
        ComputeNodeProfile(
            node_id="worker-2",
            cached_collateral_hashes=frozenset({"b" * 64}),
        ),
    ]
    matched_nodes = col_mod.find_worker_cache_nodes("b" * 64, nodes)
    assert matched_nodes == ["worker-1", "worker-2"]

    jobs = [
        JobSpec(
            id="job-zeta",
            run_id="run-1",
            name="train",
            command="echo ok",
            status=JobStatus(state=JobState.RUNNING),
            collateral_ids=["col-ttl"],
        ),
        JobSpec(
            id="job-alpha",
            run_id="run-1",
            name="prep",
            command="echo ok",
            status=JobStatus(state=JobState.PENDING),
            collateral_ids=["col-ttl"],
        ),
    ]

    admin_rows = col_mod.build_collateral_rows(
        [b_ttl, b_quar], jobs, nodes, is_admin=True
    )
    assert admin_rows[0]["in_use"] is True
    assert admin_rows[0]["usage_display"] == "job-alpha\njob-zeta"
    assert admin_rows[0]["kind_tier"] == "TEMPORARY / DATASET"
    assert admin_rows[0]["worker_caches"] == "worker-1, worker-2"
    assert admin_rows[0]["worker_caches_multiline"] == "worker-1\nworker-2"
    assert admin_rows[1]["verdict"] == "YARA match: SuspiciousMacro"

    user_rows = col_mod.build_collateral_rows(
        [b_ttl, b_quar], jobs, nodes, is_admin=False
    )
    assert user_rows[0]["worker_caches"] == "None"
    assert user_rows[1]["verdict"] == "QUARANTINED"

    # TTL column and remaining countdown formatting
    assert any(c["name"] == "ttl_remaining" for c in col_mod.COLLATERAL_TABLE_COLUMNS)
    assert col_mod.compute_remaining_ttl_display(b_perm, now=t0) == "Permanent"
    assert col_mod.compute_remaining_ttl_display(b_ttl, now=t0) == "1h 0m"
    assert (
        col_mod.compute_remaining_ttl_display(b_ttl, now=t0 + timedelta(seconds=3601))
        == "Expired"
    )
    assert (
        col_mod.compute_remaining_ttl_display(b_quar, now=t0, default_ttl_seconds=None)
        == "Default"
    )


@pytest.mark.asyncio
async def test_render_collateral_section_actions(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
    fake_table: Any,
) -> None:
    """Verify Collateral table slots, slide-over drawer, Promote, and Delete dispatch."""
    buttons: dict[str, Any] = {}
    notifications: list[str] = []
    tables: list[Any] = []

    def _cap_table(**kwargs: Any) -> Any:
        tbl = fake_table(**kwargs)
        tbl.selected = []
        tables.append(tbl)
        return tbl

    class _FakeBtn:
        def __init__(self, label: str, on_click: Any = None) -> None:
            self.label = label
            self.enabled = True
            self._on_click = on_click
            if on_click is not None:
                buttons[label] = on_click

        def classes(self, *_a: object) -> Any:
            return self

        def props(self, *_a: object) -> Any:
            return self

        def on_click(self, fn: Any) -> Any:
            self._on_click = fn
            buttons[self.label] = fn
            return self

        def set_text(self, txt: str) -> None:
            self.label = txt
            if self._on_click is not None:
                buttons[txt] = self._on_click

        def enable(self) -> None:
            self.enabled = True

        def disable(self) -> None:
            self.enabled = False

    created_buttons: list[_FakeBtn] = []

    def _cap_button(label: str = "", *_a: object, **kwargs: Any) -> Any:
        btn = _FakeBtn(label, kwargs.get("on_click"))
        created_buttons.append(btn)
        return btn

    class _FakeInput:
        def __init__(self, value: Any = None) -> None:
            self.value = value

        def classes(self, *_a: object) -> Any:
            return self

        def props(self, *_a: object) -> Any:
            return self

    fake_ui = SimpleNamespace(
        label=lambda *_a, **_k: fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        badge=lambda *_a, **_k: fake_el(),
        dialog=lambda *_a, **_k: fake_el(),
        switch=lambda *_a, **kw: _FakeInput(kw.get("value", True)),
        number=lambda *_a, **kw: _FakeInput(kw.get("value", 300.0)),
        input=lambda *_a, **kw: _FakeInput(kw.get("value", "")),
        table=_cap_table,
        button=_cap_button,
        notify=lambda msg, **_k: notifications.append(msg),
    )
    monkeypatch.setattr(col_mod, "ui", fake_ui)
    monkeypatch.setattr(_col_board, "ui", fake_ui)
    monkeypatch.setattr(_col_dialogs, "ui", fake_ui)

    b_temp = _make_bundle("col-unused", owner="alice", tier=CollateralTier.TEMPORARY)
    executed: list[Any] = []
    mutated_calls: list[bool] = []

    class _FakePipeline:
        def execute(self, msg: Any) -> Any:
            executed.append(msg)
            if isinstance(msg, ListCollateralQuery):
                return [b_temp]
            if isinstance(msg, GetCollateralGcConfigQuery):
                return CollateralGcSettingsStatus(
                    interval_seconds=120.0, max_age_seconds=3600
                )
            if isinstance(msg, UpdateCollateralGcConfigCommand):
                return CollateralGcSettingsStatus(
                    enabled=bool(msg.enabled),
                    interval_seconds=float(msg.interval_seconds or 120.0),
                    max_age_seconds=None if msg.clear_max_age else msg.max_age_seconds,
                    high_watermark_bytes=None
                    if msg.clear_high_watermark
                    else msg.high_watermark_bytes,
                )
            if isinstance(msg, PromoteCollateralCommand):
                return b_temp.model_copy(update={"tier": CollateralTier.PERMANENT})
            if isinstance(msg, DeleteCollateralCommand):
                return b_temp.id
            return None

    async def _on_mutated() -> None:
        mutated_calls.append(True)

    ident = Identity(user_id="admin", roles=frozenset({"admin"}))
    pipeline: Any = _FakePipeline()
    await col_mod.render_collateral_section(
        pipeline,
        ident,
        [],
        [],
        is_admin=True,
        on_mutated=_on_mutated,
    )

    table_count = len(tables)
    assert table_count == 1
    admin_table = tables[0]
    admin_col_names = [c["name"] for c in admin_table.columns]
    assert "kind_tier" in admin_col_names
    assert "worker_caches" in admin_col_names
    assert "body-cell-kind_tier" in admin_table.slots
    assert "body-cell-state" in admin_table.slots
    assert "body-cell-usage_display" in admin_table.slots
    assert "body-cell-worker_caches" in admin_table.slots
    assert "body-cell-actions" in admin_table.slots
    assert "body-selection" in admin_table.slots

    admin_row = admin_table.rows[0]
    assert admin_row["can_promote"] is True
    assert admin_row["can_delete"] is True

    # Open slide-over inspection drawer
    admin_table.handlers["inspect_collateral"](SimpleNamespace(args=admin_row))
    assert "Close" in buttons

    # Trigger promote via table slot event
    await admin_table.handlers["promote_collateral"](SimpleNamespace(args=admin_row))
    promoted_cmds = [m for m in executed if isinstance(m, PromoteCollateralCommand)]
    promoted_count = len(promoted_cmds)
    assert promoted_count == 1
    assert promoted_cmds[0].collateral_id == "col-unused"
    mutated_after_promote = len(mutated_calls)
    assert mutated_after_promote == 1

    # Trigger delete confirmation dialog and confirm deletion
    admin_table.handlers["delete_collateral"](SimpleNamespace(args=admin_row))
    assert "Delete" in buttons
    await buttons["Delete"]()
    deleted_cmds = [m for m in executed if isinstance(m, DeleteCollateralCommand)]
    deleted_count = len(deleted_cmds)
    assert deleted_count == 1
    assert deleted_cmds[0].collateral_id == "col-unused"
    mutated_after_delete = len(mutated_calls)
    assert mutated_after_delete == 2

    # Open GC settings modal (admin only) and save configuration
    assert "GC Settings" in buttons
    buttons["GC Settings"]()
    assert "Save GC Config" in buttons
    await buttons["Save GC Config"]()
    gc_cmds = [m for m in executed if isinstance(m, UpdateCollateralGcConfigCommand)]
    assert len(gc_cmds) == 1
    assert gc_cmds[0].interval_seconds == 120.0
    assert gc_cmds[0].max_age_seconds == 3600
    assert len(mutated_calls) == 3

    # Non-admin user does not see worker_caches column, GC Settings, or promote/delete on another owner's bundle
    buttons.clear()
    bob_ident = Identity(user_id="bob", roles=frozenset({"user"}))
    await col_mod.render_collateral_section(
        pipeline,
        bob_ident,
        [],
        [],
        is_admin=False,
        on_mutated=_on_mutated,
    )
    assert "GC Settings" not in buttons
    user_table = tables[1]
    user_col_names = [c["name"] for c in user_table.columns]
    assert "worker_caches" not in user_col_names
    user_row = user_table.rows[0]
    assert user_row["can_promote"] is False
    assert user_row["can_delete"] is False

    # Verify filter_purgeable_selected_rows and Purge Selected dialog flow
    filtered_sel = col_mod.filter_purgeable_selected_rows(
        [
            {"id": "ok", "can_delete": True, "in_use": False, "size_bytes": 100},
            {"id": "used", "can_delete": True, "in_use": True, "size_bytes": 200},
            {"id": "noauth", "can_delete": False, "in_use": False, "size_bytes": 300},
        ]
    )
    assert [r["id"] for r in filtered_sel] == ["ok"]

    admin_table.selected = [admin_row]
    admin_table.handlers["selection"]()
    purge_sel_btns = [b for b in created_buttons if "Purge Selected (" in b.label]
    assert purge_sel_btns
    assert purge_sel_btns[0].enabled is True
    purge_sel_btns[0]._on_click()
    assert "Purge Selected" in buttons
    await buttons["Purge Selected"]()
    deleted_after_sel = [m for m in executed if isinstance(m, DeleteCollateralCommand)]
    assert len(deleted_after_sel) == 2

    # Verify Purge Unused Temporary dialog flow
    from hexaqueue_core.domain.cqrs import (
        PurgeUnusedCollateralCommand,
        PurgeUnusedCollateralResult,
    )

    orig_exec = pipeline.execute

    def _exec_with_purge(msg: Any) -> Any:
        if isinstance(msg, PurgeUnusedCollateralCommand):
            executed.append(msg)
            return PurgeUnusedCollateralResult(deleted_count=1, reclaimed_bytes=1024)
        return orig_exec(msg)

    pipeline.execute = _exec_with_purge
    purge_unused_btns = [
        b for b in created_buttons if "Purge Unused Temporary (" in b.label
    ]
    assert purge_unused_btns
    purge_unused_btns[0]._on_click()
    assert "Purge" in buttons
    await buttons["Purge"]()
    purge_cmds = [m for m in executed if isinstance(m, PurgeUnusedCollateralCommand)]
    assert len(purge_cmds) == 1

    # Deselecting rows resets Purge Selected button to 0
    admin_table.selected = []
    admin_table.handlers["selection"]()
    assert any(
        b.label == "Purge Selected (0)" and not b.enabled for b in created_buttons
    )


@pytest.mark.asyncio
async def test_collateral_formatting_edge_cases_and_empty_error_states(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify TTL/byte formatting, positive-int parser, empty state, and query error paths."""
    b_days = _make_bundle("c-d", ttl_seconds=3 * 86400)
    b_mins = _make_bundle("c-m", ttl_seconds=600)
    b_secs = _make_bundle("c-s", ttl_seconds=30)

    assert (
        col_mod.compute_remaining_ttl_display(b_days, now=b_days.last_accessed_at)
        == "3d 0h"
    )
    assert (
        col_mod.compute_remaining_ttl_display(b_mins, now=b_mins.last_accessed_at)
        == "10m"
    )
    assert (
        col_mod.compute_remaining_ttl_display(b_secs, now=b_secs.last_accessed_at)
        == "30s"
    )

    assert col_mod._format_bytes_human(512) == "512 B"
    assert col_mod._format_bytes_human(2048) == "2.0 KB"
    assert col_mod._format_bytes_human(5 * 1024 * 1024) == "5.0 MB"
    assert col_mod._format_bytes_human(2 * 1024 * 1024 * 1024) == "2.00 GB"

    assert col_mod._parse_optional_pos_int_input(None) is None
    assert col_mod._parse_optional_pos_int_input("   ") is None
    assert col_mod._parse_optional_pos_int_input("42") == 42
    with pytest.raises(ValueError, match="Value must be >= 1"):
        col_mod._parse_optional_pos_int_input("0")

    labels: list[str] = []
    fake_ui = SimpleNamespace(
        label=lambda text="", *_a, **_k: labels.append(str(text)) or fake_el(),
        row=lambda *_a, **_k: fake_el(),
        button=lambda *_a, **_k: fake_el(),
    )
    monkeypatch.setattr(col_mod, "ui", fake_ui)
    monkeypatch.setattr(_col_board, "ui", fake_ui)
    monkeypatch.setattr(_col_dialogs, "ui", fake_ui)

    ident = Identity(user_id="alice", roles=frozenset({"user"}))

    class _EmptyPipeline:
        def execute(self, msg: Any) -> Any:
            if isinstance(msg, ListCollateralQuery):
                return []
            return None

    empty_pipe: Any = _EmptyPipeline()
    await col_mod.render_collateral_section(
        empty_pipe,
        ident,
        [],
        [],
        is_admin=False,
        on_mutated=lambda: None,
    )
    assert any("No collateral bundles registered." in lbl for lbl in labels)

    class _FailPipeline:
        def execute(self, _msg: Any) -> Any:
            raise RuntimeError("controller unreachable")

    labels.clear()
    fail_pipe: Any = _FailPipeline()
    await col_mod.render_collateral_section(
        fail_pipe,
        ident,
        [],
        [],
        is_admin=False,
        on_mutated=lambda: None,
    )
    assert any("Collateral inventory unavailable" in lbl for lbl in labels)


@pytest.mark.asyncio
async def test_collateral_dialogs_error_and_overflow_paths(
    monkeypatch: pytest.MonkeyPatch,
    fake_el: Any,
) -> None:
    """Verify Purge Selected >10 preview, error notifications, and GC config validation."""
    buttons: dict[str, Any] = {}
    notifications: list[str] = []
    labels: list[str] = []

    def _cap_button(label: str = "", *_a: object, **kwargs: Any) -> Any:
        if "on_click" in kwargs:
            buttons[label] = kwargs["on_click"]
        return fake_el()

    class _FakeInput:
        def __init__(self, value: Any = None) -> None:
            self.value = value

        def classes(self, *_a: object) -> Any:
            return self

        def props(self, *_a: object) -> Any:
            return self

    fake_ui = SimpleNamespace(
        label=lambda text="", *_a, **_k: labels.append(str(text)) or fake_el(),
        card=lambda *_a, **_k: fake_el(),
        row=lambda *_a, **_k: fake_el(),
        column=lambda *_a, **_k: fake_el(),
        dialog=lambda *_a, **_k: fake_el(),
        switch=lambda *_a, **kw: _FakeInput(kw.get("value", True)),
        number=lambda *_a, **kw: _FakeInput(kw.get("value", 0.0)),
        input=lambda *_a, **kw: _FakeInput(kw.get("value", "")),
        button=_cap_button,
        notify=lambda msg, **_k: notifications.append(msg),
    )
    monkeypatch.setattr(col_mod, "ui", fake_ui)
    monkeypatch.setattr(_col_board, "ui", fake_ui)
    monkeypatch.setattr(_col_dialogs, "ui", fake_ui)

    ident = Identity(user_id="admin", roles=frozenset({"admin"}))

    class _BoomPipeline:
        def execute(self, _msg: Any) -> Any:
            raise RuntimeError("boom")

    boom_pipe: Any = _BoomPipeline()
    mutated = 0

    async def _on_mutated() -> None:
        nonlocal mutated
        mutated += 1

    # Purge Selected with 12 items triggers '... and 2 more' and handles partial/full errors
    many_rows = [
        {
            "id": f"c-{i}",
            "filename": f"file-{i}.bin",
            "size_bytes": 100,
            "can_delete": True,
            "in_use": False,
        }
        for i in range(12)
    ]
    col_mod._open_purge_selected_dialog(
        boom_pipe, ident, many_rows, is_admin=True, on_mutated=_on_mutated
    )
    assert any("and 2 more" in lbl for lbl in labels)
    await buttons["Purge Selected"]()
    assert any("Failed to delete 12 bundle(s)" in n for n in notifications)

    # Empty eligible selection is a safe no-op
    col_mod._open_purge_selected_dialog(
        boom_pipe,
        ident,
        [{"id": "x", "can_delete": False, "in_use": False}],
        is_admin=True,
        on_mutated=_on_mutated,
    )

    # Purge Unused error path
    notifications.clear()
    col_mod._open_purge_unused_dialog(
        boom_pipe, ident, 1, 100, is_admin=True, on_mutated=_on_mutated
    )
    await buttons["Purge"]()
    assert any("Purge failed: boom" in n for n in notifications)

    # Delete single bundle error path
    notifications.clear()
    col_mod._open_delete_dialog(
        boom_pipe,
        ident,
        {"id": "c-1", "filename": "f.bin"},
        is_admin=True,
        on_mutated=_on_mutated,
    )
    await buttons["Delete"]()
    assert any("Delete failed: boom" in n for n in notifications)

    # GC Config dialog invalid TTL validation path
    notifications.clear()
    fake_ui.input = lambda *_a, **_k: _FakeInput("0")
    col_mod._open_gc_config_dialog(
        boom_pipe,
        ident,
        CollateralGcSettingsStatus(
            interval_seconds=60.0, max_age_seconds=None, config_drift=True
        ),
        on_mutated=_on_mutated,
    )
    await buttons["Save GC Config"]()
    assert any("Invalid GC settings" in n for n in notifications)

    # Valid number/input triggers boom_pipe dispatch error notification
    notifications.clear()
    fake_ui.input = lambda *_a, **kw: _FakeInput(kw.get("value", ""))
    fake_ui.number = lambda *_a, **kw: _FakeInput(kw.get("value", 60.0))
    col_mod._open_gc_config_dialog(
        boom_pipe,
        ident,
        CollateralGcSettingsStatus(
            interval_seconds=60.0, max_age_seconds=3600, config_drift=False
        ),
        on_mutated=_on_mutated,
    )
    await buttons["Save GC Config"]()
    assert any("Failed to update GC settings: boom" in n for n in notifications)

    # Inspect drawer using real build_collateral_rows output (covers verdict detail + worker_caches_multiline)
    fake_ui.badge = lambda *_a, **_k: fake_el()
    fake_ui.separator = lambda *_a, **_k: fake_el()
    insp_bundle = _make_bundle(
        "col-insp-1",
        owner="alice",
        tier=CollateralTier.TEMPORARY,
        state=CollateralState.QUARANTINED,
        quarantine_reason="YARA match",
    )
    row_full = col_mod.build_collateral_rows(
        [insp_bundle],
        [],
        [
            ComputeNodeProfile(
                node_id="worker-cache-1",
                cached_collateral_hashes=frozenset({insp_bundle.sha256_checksum}),
            )
        ],
        is_admin=True,
        identity=ident,
    )[0]
    col_mod.open_collateral_inspection_drawer(row_full, is_admin=True)
    assert "Close" in buttons

    # Also cover ListComputeNodesQuery non-empty + promote/delete handlers no-op guards
    from hexaqueue_core.domain.cqrs import (
        GetCollateralGcConfigQuery,
        ListComputeNodesQuery,
    )

    class _NodesPipeline:
        def execute(self, msg: Any) -> Any:
            if isinstance(msg, ListCollateralQuery):
                return [insp_bundle]
            if isinstance(msg, ListComputeNodesQuery):
                return [ComputeNodeProfile(node_id="compute-1")]
            if isinstance(msg, GetCollateralGcConfigQuery):
                raise RuntimeError("gc unavailable")
            return None

    fake_ui.table = lambda **kw: SimpleNamespace(
        columns=kw.get("columns", []),
        rows=kw.get("rows", []),
        selected=[],
        classes=lambda *_a: None,
        add_slot=lambda *_a: None,
        on=lambda *_a: None,
    )
    # Minimal table supporting .classes/.add_slot/.on
    tables_n: list[Any] = []

    class _MinTable:
        def __init__(self, **kw: Any) -> None:
            self.rows = kw.get("rows", [])
            self.selected: list[Any] = []
            self.handlers: dict[str, Any] = {}

        def classes(self, *_a: object) -> Any:
            return self

        def add_slot(self, *_a: object) -> None:
            return None

        def on(self, ev: str, fn: Any) -> None:
            self.handlers[ev] = fn

    def _cap_min_table(**kw: Any) -> _MinTable:
        t = _MinTable(**kw)
        tables_n.append(t)
        return t

    class _MinBtn:
        def classes(self, *_a: object) -> Any:
            return self

        def props(self, *_a: object) -> Any:
            return self

        def on_click(self, *_a: object) -> Any:
            return self

        def set_text(self, *_a: object) -> None:
            return None

        def enable(self) -> None:
            return None

        def disable(self) -> None:
            return None

    fake_ui.button = lambda *_a, **_k: _MinBtn()
    fake_ui.table = _cap_min_table
    nodes_pipe: Any = _NodesPipeline()
    await col_mod.render_collateral_section(
        nodes_pipe, ident, [], [], is_admin=True, on_mutated=_on_mutated
    )
    assert len(tables_n) == 1
    # Guarded no-op event calls
    tables_n[0].handlers["inspect_collateral"](SimpleNamespace(args=None))
    await tables_n[0].handlers["promote_collateral"](SimpleNamespace(args=None))
    tables_n[0].handlers["delete_collateral"](SimpleNamespace(args=None))

    # Promote error path when PromoteCollateralCommand raises
    class _FailPromotePipe(_NodesPipeline):
        def execute(self, msg: Any) -> Any:
            if isinstance(msg, PromoteCollateralCommand):
                raise RuntimeError("promote err")
            return super().execute(msg)

    fail_prom_pipe: Any = _FailPromotePipe()
    tables_n.clear()
    await col_mod.render_collateral_section(
        fail_prom_pipe, ident, [], [], is_admin=True, on_mutated=_on_mutated
    )
    await tables_n[0].handlers["promote_collateral"](
        SimpleNamespace(args=tables_n[0].rows[0])
    )
    assert any("Promote failed: promote err" in n for n in notifications)

    # Non-admin user_row in build_collateral_rows with active_pin_count > 0
    pinned_bundle = _make_bundle("col-pinned", owner="bob").model_copy(
        update={"active_pin_count": 2}
    )
    pinned_rows = col_mod.build_collateral_rows([pinned_bundle], [], [], is_admin=False)
    assert pinned_rows[0]["in_use"] is True
    assert pinned_rows[0]["usage_display"] == "2 pin(s)"
    assert col_mod.compute_auto_removal_display(pinned_bundle) == "LRU / Default TTL"

    # Permanent bundle auto_removal display
    perm_bundle = _make_bundle("col-perm-disp", tier=CollateralTier.PERMANENT)
    assert col_mod.compute_auto_removal_display(perm_bundle) == "Never (Permanent)"

    # Explicit ttl_seconds auto_removal display
    ttl_bundle = _make_bundle("col-ttl-disp", ttl_seconds=7200)
    assert col_mod.compute_auto_removal_display(ttl_bundle).endswith(" UTC")

    # Negative interval in GC config dialog hits interval_val <= 0 guard
    fake_ui.button = _cap_button
    fake_ui.number = lambda *_a, **_k: _FakeInput(-5.0)
    fake_ui.input = lambda *_a, **_k: _FakeInput("")
    notifications.clear()
    col_mod._open_gc_config_dialog(
        boom_pipe,
        ident,
        CollateralGcSettingsStatus(interval_seconds=60.0),
        on_mutated=_on_mutated,
    )
    await buttons["Save GC Config"]()
    assert any("Sweep interval must be > 0" in n for n in notifications)

    # Guarded _on_promote / _on_delete when row lacks permission or is in_use
    unauth_row = {**row_full, "can_promote": False, "can_delete": False, "in_use": True}
    await tables_n[0].handlers["promote_collateral"](SimpleNamespace(args=unauth_row))
    tables_n[0].handlers["delete_collateral"](SimpleNamespace(args=unauth_row))

    # Partial success + partial error in Purge Selected dialog
    class _PartialPipe:
        def execute(self, msg: Any) -> Any:
            if (
                isinstance(msg, DeleteCollateralCommand)
                and msg.collateral_id == "c-fail"
            ):
                raise RuntimeError("locked")
            return "ok"

    notifications.clear()
    partial_pipe: Any = _PartialPipe()
    col_mod._open_purge_selected_dialog(
        partial_pipe,
        ident,
        [
            {
                "id": "c-ok",
                "filename": "ok.bin",
                "size_bytes": 512,
                "can_delete": True,
                "in_use": False,
            },
            {
                "id": "c-fail",
                "filename": "fail.bin",
                "size_bytes": 512,
                "can_delete": True,
                "in_use": False,
            },
        ],
        is_admin=True,
        on_mutated=_on_mutated,
    )
    await buttons["Purge Selected"]()
    assert any("Deleted 1 selected bundle(s)" in n for n in notifications)
    assert any("Failed to delete 1 bundle(s)" in n for n in notifications)

    # Open inspection drawer with DrawerUIState(host=...)
    from hexaqueue_dashboard.adapters.ui.state import DrawerUIState

    col_mod.open_collateral_inspection_drawer(
        row_full, is_admin=False, drawer_state=DrawerUIState(host=fake_el())
    )

    # ListComputeNodesQuery raising falls back to passed worker telemetry nodes
    class _FailNodesPipe(_NodesPipeline):
        def execute(self, msg: Any) -> Any:
            if isinstance(msg, ListComputeNodesQuery):
                raise RuntimeError("nodes err")
            return super().execute(msg)

    fail_nodes_pipe: Any = _FailNodesPipe()
    fake_ui.button = lambda *_a, **_k: _MinBtn()
    tables_n.clear()
    await col_mod.render_collateral_section(
        fail_nodes_pipe, ident, [], [], is_admin=True, on_mutated=_on_mutated
    )
    assert len(tables_n) == 1

    # Also cover compute_remaining_ttl_display with explicit naive datetime and expired default
    naive_b = _make_bundle("c-naive", ttl_seconds=90)
    assert (
        col_mod.compute_remaining_ttl_display(naive_b, now=naive_b.last_accessed_at)
        == "1m"
    )
    assert (
        col_mod.compute_remaining_ttl_display(
            naive_b,
            now=naive_b.last_accessed_at + timedelta(seconds=200),
        )
        == "Expired"
    )
    # Default now=None + PERMANENT-only render (eligible_count == 0) + on_cleared callback
    assert col_mod.compute_remaining_ttl_display(perm_bundle) == "Permanent"
    cleared: list[bool] = []
    fake_ui.button = _cap_button
    col_mod._open_purge_selected_dialog(
        partial_pipe,
        ident,
        [
            {
                "id": "c-ok",
                "filename": "ok.bin",
                "size_bytes": 10,
                "can_delete": True,
                "in_use": False,
            }
        ],
        is_admin=True,
        on_mutated=_on_mutated,
        on_cleared=lambda: cleared.append(True),
    )
    await buttons["Purge Selected"]()
    assert cleared == [True]

    class _PermOnlyPipe:
        def execute(self, msg: Any) -> Any:
            if isinstance(msg, ListCollateralQuery):
                return [perm_bundle]
            return None

    fake_ui.button = lambda *_a, **_k: _MinBtn()
    perm_pipe: Any = _PermOnlyPipe()
    await col_mod.render_collateral_section(
        perm_pipe, ident, [], [], is_admin=False, on_mutated=_on_mutated
    )
