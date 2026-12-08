"""Unit tests for responsive Quasar table helpers in `tables.py`."""

from __future__ import annotations

from types import SimpleNamespace

from hexaqueue_dashboard.adapters.ui import tables as tables_mod


def test_mark_secondary_columns_adds_responsive_classes_immutably() -> None:
    """Verify secondary columns receive hidden md:table-cell without mutating input."""
    original: list[dict[str, object]] = [
        {"name": "id", "label": "ID", "field": "id"},
        {
            "name": "owner",
            "label": "Owner",
            "field": "owner",
            "classes": "font-mono",
            "headerClasses": "text-left",
        },
    ]

    updated = tables_mod.mark_secondary_columns(original, {"owner"})

    assert "classes" not in original[1] or original[1]["classes"] == "font-mono"
    assert "classes" not in updated[0]
    assert updated[1]["classes"] == "font-mono max-lg:hidden"
    assert updated[1]["headerClasses"] == "text-left max-lg:hidden"

    # Idempotent if called again
    updated_twice = tables_mod.mark_secondary_columns(updated, {"owner"})
    assert updated_twice[1]["classes"] == "font-mono max-lg:hidden"


def test_build_mobile_card_slot_includes_selection_badges_actions_and_click() -> None:
    """Verify build_mobile_card_slot wires optional checkbox, badge, actions, and rowClick."""
    slot_html = tables_mod.build_mobile_card_slot(
        title_expr="props.row.filename",
        subtitle_expr="props.row.id",
        badge_html="<q-badge>{{ props.row.state }}</q-badge>",
        actions_html='<q-btn icon="visibility" />',
        selectable=True,
        select_disable_expr="props.row.in_use",
        select_aria_expr="'Select ' + props.row.filename",
        clickable_row=True,
        exclude_fields=("actions", "state"),
    )

    assert "props.row.filename" in slot_html
    assert "props.row.id" in slot_html
    assert "<q-badge>{{ props.row.state }}</q-badge>" in slot_html
    assert '<q-btn icon="visibility" />' in slot_html
    assert "<q-checkbox" in slot_html
    assert "props.selected = $event" in slot_html
    assert "$parent.$emit('rowClick'" in slot_html
    assert "'actions', 'state'" in slot_html


def test_create_responsive_table_wraps_overflow_and_sets_grid_prop(
    monkeypatch,
    fake_el,
    fake_table,
) -> None:
    """Verify create_responsive_table wraps table in overflow-x-auto and sets :grid."""
    col_classes: list[str] = []
    table_classes: list[str] = []
    table_props: list[str] = []
    created_tables: list[object] = []

    class _FakeCol(fake_el):
        def classes(self, cls: str = "", *_args: object):
            col_classes.append(cls)
            return self

    class _RecordingTable(fake_table):
        def classes(self, cls: str = "", *_args: object):
            table_classes.append(cls)
            return self

        def props(self, prop_str: str = "", *_args: object):
            table_props.append(prop_str)
            return self

    def _make_table(**kwargs: object) -> _RecordingTable:
        tbl = _RecordingTable(**kwargs)
        created_tables.append(tbl)
        return tbl

    monkeypatch.setattr(
        tables_mod,
        "ui",
        SimpleNamespace(column=lambda: _FakeCol(), table=_make_table),
    )

    card_slot = tables_mod.build_mobile_card_slot(title_expr="props.row.name")
    table = tables_mod.create_responsive_table(
        columns=[
            {"name": "name", "label": "Name", "field": "name"},
            {"name": "owner", "label": "Owner", "field": "owner"},
        ],
        rows=[{"name": "job-1", "owner": "alice"}],
        row_key="name",
        secondary_columns=("owner",),
        pagination={"rowsPerPage": 10},
        selection="multiple",
        props="dense flat",
        mobile_card_slot=card_slot,
    )

    assert "w-full overflow-x-auto" in col_classes
    assert "hq-responsive-table" in table_classes[0]
    assert "dense flat" in table_props
    assert table.columns[1]["classes"] == "max-lg:hidden"
    assert "item" in table.slots
    assert created_tables[0] is table
