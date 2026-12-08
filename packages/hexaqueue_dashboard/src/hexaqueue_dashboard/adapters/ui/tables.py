"""Shared responsive Quasar table and mobile card helpers for Hexaqueue Dashboard.

Notes/Architectural Intent:
    Centralizes ``:grid="$q.screen.lt.sm"`` mobile card rendering,
    ``w-full overflow-x-auto`` table wrappers, and ``hidden md:table-cell``
    secondary column priority classes across all dashboard ``ui.table`` boards.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from nicegui import ui

_RESPONSIVE_TABLE_CLASS = "hq-responsive-table"
_SECONDARY_CELL_CLASS = "max-lg:hidden"


def _merge_css_classes(existing: object, addition: str) -> str:
    """Append ``addition`` to an existing space-separated class string if absent."""
    base = str(existing).strip() if existing else ""
    if not base:
        return addition
    tokens = base.split()
    for part in addition.split():
        if part not in tokens:
            tokens.append(part)
    return " ".join(tokens)


def mark_secondary_columns(
    columns: list[dict[str, object]],
    secondary_names: Collection[str],
) -> list[dict[str, object]]:
    """Return column definitions with ``max-lg:hidden`` on secondary columns.

    Args:
        columns: Original NiceGUI/Quasar table column definitions.
        secondary_names: Column ``name`` values to hide on narrow ``sm``/``md`` tables.

    Returns:
        New list of column dictionaries with responsive classes applied.

    Notes/Architectural Intent:
        Uses ``max-lg:hidden`` rather than ``hidden lg:table-cell`` because
        Quasar's ``.hidden`` utility sets ``display: none !important`` and
        would otherwise override ``lg:table-cell`` on desktop/laptop screens.
    """
    secondary_set = set(secondary_names)
    result: list[dict[str, object]] = []
    for col in columns:
        updated = dict(col)
        if str(updated.get("name", "")) in secondary_set:
            updated["classes"] = _merge_css_classes(
                updated.get("classes"), _SECONDARY_CELL_CLASS
            )
            updated["headerClasses"] = _merge_css_classes(
                updated.get("headerClasses"), _SECONDARY_CELL_CLASS
            )
        result.append(updated)
    return result


def build_mobile_card_slot(
    *,
    title_expr: str = "props.row.name || props.row.id",
    subtitle_expr: str | None = None,
    badge_html: str = "",
    actions_html: str = "",
    selectable: bool = False,
    select_disable_expr: str = "false",
    select_aria_expr: str = "'Select row'",
    clickable_row: bool = False,
    exclude_fields: tuple[str, ...] = ("actions",),
) -> str:
    """Build a Quasar ``item`` slot template for mobile ``:grid`` table cards.

    Args:
        title_expr: Vue expression for the card header title.
        subtitle_expr: Optional Vue expression for a monospace subtitle line.
        badge_html: Optional Quasar ``<q-badge>`` markup for the card header.
        actions_html: Optional Quasar ``<q-btn>`` markup for the card footer.
        selectable: Whether to render a ``<q-checkbox>`` bound to ``props.selected``.
        select_disable_expr: Vue expression disabling the selection checkbox.
        select_aria_expr: Vue expression for the selection checkbox ``aria-label``.
        clickable_row: Whether tapping the card emits ``rowClick`` to NiceGUI.
        exclude_fields: Column ``name`` values omitted from the card key-value body.

    Returns:
        Vue template string suitable for ``table.add_slot("item", ...)``.

    Notes/Architectural Intent:
        Preserves custom status badges, multi-select checkboxes, row-click
        inspection, and row action buttons when ``QTable`` switches to
        ``grid`` mode on viewports narrower than ``600px``.
    """
    excluded_js = ", ".join(f"'{field}'" for field in exclude_fields)
    click_attr = (
        " @click=\"$parent.$emit('rowClick', $event, props.row, props.rowIndex)\""
        if clickable_row
        else ""
    )
    cursor_cls = " cursor-pointer" if clickable_row else ""

    checkbox_block = ""
    if selectable:
        checkbox_block = f"""
                    <q-checkbox
                        dense
                        :model-value="props.selected"
                        :disable="{select_disable_expr}"
                        :aria-label="{select_aria_expr}"
                        @click.stop
                        @update:model-value="props.selected = $event"
                    />"""

    subtitle_block = ""
    if subtitle_expr:
        subtitle_block = (
            f'<div class="text-xs font-mono text-slate-400 break-all">'
            f"{{{{ {subtitle_expr} }}}}</div>"
        )

    badge_block = ""
    if badge_html:
        badge_block = f'<div class="shrink-0">{badge_html}</div>'

    actions_block = ""
    if actions_html:
        actions_block = f"""
                <q-separator dark class="my-2" />
                <div class="row justify-end q-gutter-xs" @click.stop>
                    {actions_html}
                </div>"""

    return f"""
        <div class="q-pa-xs col-xs-12 col-sm-6 max-w-full min-w-0">
            <q-card flat bordered class="bg-slate-900 border-slate-700 text-slate-100 p-3 w-full max-w-full overflow-hidden{cursor_cls}"{click_attr}>
                <div class="flex items-start justify-between gap-2">
                    <div class="flex items-start gap-2 min-w-0">{checkbox_block}
                        <div class="min-w-0">
                            <div class="font-semibold text-sm break-all">{{{{ {title_expr} }}}}</div>
                            {subtitle_block}
                        </div>
                    </div>
                    {badge_block}
                </div>
                <q-separator dark class="my-2" />
                <div class="grid grid-cols-2 gap-x-3 gap-y-1.5 text-xs">
                    <template v-for="col in props.cols" :key="col.name">
                        <div v-if="![{excluded_js}].includes(col.name)" class="min-w-0">
                            <div class="text-slate-400 text-[11px]">{{{{ col.label }}}}</div>
                            <div class="font-mono text-slate-100 break-all whitespace-pre-line">{{{{ col.value }}}}</div>
                        </div>
                    </template>
                </div>{actions_block}
            </q-card>
        </div>
    """


def create_responsive_table(
    *,
    columns: list[dict[str, object]],
    rows: list[dict[str, Any]],
    row_key: str,
    secondary_columns: Collection[str] = (),
    pagination: dict[str, Any] | None = None,
    selection: str | None = None,
    classes: str = "w-full mt-2",
    props: str = "",
    mobile_card_slot: str | None = None,
    ui_mod: Any = None,
) -> Any:
    """Create a NiceGUI ``ui.table`` wrapped for mobile grid and overflow safety.

    Args:
        columns: Table column definitions.
        rows: Table row dictionaries.
        row_key: Unique row key field name.
        secondary_columns: Column names hidden below the ``md`` breakpoint in
            table mode via ``hidden md:table-cell``.
        pagination: Optional Quasar pagination dictionary.
        selection: Optional Quasar selection mode (e.g. ``"multiple"``).
        classes: Tailwind classes applied to the ``ui.table`` element.
        props: Additional Quasar props string appended to ``:grid="$q.screen.lt.sm"``.
        mobile_card_slot: Optional Quasar ``item`` slot template string.
        ui_mod: Optional NiceGUI ``ui`` module or test stub.

    Returns:
        The created NiceGUI ``ui.table`` instance.

    Notes/Architectural Intent:
        Wraps the table in ``w-full overflow-x-auto`` so wide desktop tables
        never cause document-level horizontal scrolling, while enabling
        ``:grid="$q.screen.lt.sm"`` on mobile viewports.
    """
    responsive_cols = (
        mark_secondary_columns(columns, secondary_columns)
        if secondary_columns
        else list(columns)
    )
    table_kwargs: dict[str, Any] = {
        "columns": responsive_cols,
        "rows": rows,
        "row_key": row_key,
    }
    if pagination is not None:
        table_kwargs["pagination"] = pagination
    if selection is not None:
        table_kwargs["selection"] = selection

    active_ui = ui if ui_mod is None else ui_mod
    combined_classes = _merge_css_classes(classes, _RESPONSIVE_TABLE_CLASS)
    wrapper_fn = getattr(active_ui, "column", None) or getattr(active_ui, "row", None)
    if wrapper_fn is not None:
        with wrapper_fn().classes("w-full overflow-x-auto"):
            table = active_ui.table(**table_kwargs)
    else:
        table = active_ui.table(**table_kwargs)
    if hasattr(table, "classes"):
        table = table.classes(combined_classes)
    if props and hasattr(table, "props"):
        table = table.props(props)
    if mobile_card_slot and hasattr(table, "add_slot"):
        table.add_slot("item", mobile_card_slot)
    return table


__all__ = [
    "build_mobile_card_slot",
    "create_responsive_table",
    "mark_secondary_columns",
]
