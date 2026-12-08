"""Shared responsive UI layout primitives for Hexaqueue Dashboard.

Notes/Architectural Intent:
    Provides reusable responsive toolbar rows, action button groups, and
    structured key-value metric strips (`render_kv_strip`) so dashboard views
    avoid horizontal overflow on mobile viewports and eliminate ``|``-delimited
    inline text concatenation.
"""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import Any

from nicegui import ui


@contextmanager
def toolbar_row(extra_classes: str = "mt-2", *, ui_mod: Any = None) -> Generator[Any]:
    """Yield a responsive flex-wrap toolbar row container.

    Args:
        extra_classes: Additional Tailwind utility classes appended to the row.
        ui_mod: Optional NiceGUI ``ui`` module or test stub.

    Yields:
        The NiceGUI ``ui.row`` context object.

    Notes/Architectural Intent:
        Standardizes ``w-full items-center justify-between flex-wrap gap-2``
        across section headers and action toolbars so controls wrap cleanly on
        narrow viewports without causing horizontal page scroll.
    """
    active_ui = ui if ui_mod is None else ui_mod
    cls = f"w-full items-center justify-between flex-wrap gap-2 {extra_classes}".strip()
    with active_ui.row().classes(cls) as row:
        yield row


@contextmanager
def action_group_row(extra_classes: str = "", *, ui_mod: Any = None) -> Generator[Any]:
    """Yield a wrapping row container for grouped toolbar action buttons.

    Args:
        extra_classes: Additional Tailwind utility classes appended to the row.
        ui_mod: Optional NiceGUI ``ui`` module or test stub.

    Yields:
        The NiceGUI ``ui.row`` context object.
    """
    active_ui = ui if ui_mod is None else ui_mod
    cls = f"items-center flex-wrap gap-2 {extra_classes}".strip()
    with active_ui.row().classes(cls) as row:
        yield row


def render_kv_strip(
    items: Sequence[tuple[str, object]],
    *,
    extra_classes: str = "mt-1",
    label_classes: str = "text-slate-400",
    value_classes: str = "text-slate-100 font-semibold break-all",
    ui_mod: Any = None,
) -> None:
    """Render a responsive wrapping key-value strip instead of ``|``-delimited text.

    Args:
        items: Sequence of ``(label, value)`` pairs to display.
        extra_classes: Additional Tailwind utility classes for the outer row.
        label_classes: Tailwind classes applied to each key label.
        value_classes: Tailwind classes applied to each value label.
        ui_mod: Optional NiceGUI ``ui`` module or test stub.

    Notes/Architectural Intent:
        Replaces brittle ``" | ".join(...)`` status lines with semantic
        wrapping key-value pairs that align cleanly on desktop and wrap
        without horizontal overflow on 390px mobile viewports.
    """
    if not items:
        return
    active_ui = ui if ui_mod is None else ui_mod
    cls = f"w-full flex-wrap items-center gap-x-4 gap-y-1 {extra_classes}".strip()
    with active_ui.row().classes(cls):
        for key, val in items:
            with active_ui.row().classes("items-baseline gap-1 text-xs font-mono"):
                active_ui.label(f"{key}:").classes(label_classes)
                active_ui.label(str(val)).classes(value_classes)


def configure_responsive_drawer(dialog: Any) -> Any:
    """Configure a NiceGUI right-side ``ui.dialog`` to maximize on ``< 600px`` phones.

    Args:
        dialog: NiceGUI ``ui.dialog`` instance.

    Returns:
        The configured dialog instance.

    Notes/Architectural Intent:
        Tags the dialog with ``hq-mobile-dialog`` so ``static/responsive_layout.js``
        can toggle Quasar's ``maximized`` prop reactively via ``matchMedia``.
    """
    if hasattr(dialog, "props"):
        dialog = dialog.props("position=right full-height")
    if hasattr(dialog, "classes"):
        dialog = dialog.classes("hq-mobile-dialog")
    return dialog


__all__ = [
    "action_group_row",
    "configure_responsive_drawer",
    "render_kv_strip",
    "toolbar_row",
]
