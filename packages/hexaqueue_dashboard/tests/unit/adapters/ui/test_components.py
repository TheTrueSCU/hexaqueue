"""Unit tests for shared responsive UI layout primitives in `components.py`."""

from __future__ import annotations

from types import SimpleNamespace

from hexaqueue_dashboard.adapters.ui import components as comp_mod


def test_toolbar_row_and_action_group_row_apply_flex_wrap(monkeypatch) -> None:
    """Verify toolbar_row and action_group_row apply flex-wrap and gap-2 classes."""
    recorded_classes: list[str] = []

    class _FakeRow:
        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def classes(self, cls: str):
            recorded_classes.append(cls)
            return self

    monkeypatch.setattr(comp_mod, "ui", SimpleNamespace(row=lambda: _FakeRow()))

    with comp_mod.toolbar_row("mt-4"):
        pass
    with comp_mod.action_group_row("justify-end"):
        pass

    assert len(recorded_classes) == 2
    assert "flex-wrap" in recorded_classes[0]
    assert "gap-2" in recorded_classes[0]
    assert "mt-4" in recorded_classes[0]
    assert "flex-wrap" in recorded_classes[1]
    assert "gap-2" in recorded_classes[1]
    assert "justify-end" in recorded_classes[1]


def test_render_kv_strip_renders_pairs_and_skips_empty(monkeypatch) -> None:
    """Verify render_kv_strip emits key-value labels and is a no-op when empty."""
    labels: list[str] = []
    row_classes: list[str] = []

    class _FakeEl:
        def __enter__(self):
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def classes(self, cls: str):
            row_classes.append(cls)
            return self

    def _label(text: str):
        labels.append(text)
        return _FakeEl()

    monkeypatch.setattr(
        comp_mod,
        "ui",
        SimpleNamespace(row=lambda: _FakeEl(), label=_label),
    )

    comp_mod.render_kv_strip([])
    assert labels == []

    comp_mod.render_kv_strip([("Desired", 2), ("Ready", "1")])
    assert labels == ["Desired:", "2", "Ready:", "1"]
    assert any("flex-wrap" in cls for cls in row_classes)


def test_configure_responsive_drawer_adds_props_and_class() -> None:
    """Verify configure_responsive_drawer attaches position/full-height and hq-mobile-dialog."""
    props_seen: list[str] = []
    classes_seen: list[str] = []

    class _FakeDialog:
        def props(self, p: str):
            props_seen.append(p)
            return self

        def classes(self, c: str):
            classes_seen.append(c)
            return self

    dlg = _FakeDialog()
    res = comp_mod.configure_responsive_drawer(dlg)
    assert res is dlg
    assert props_seen == ["position=right full-height"]
    assert classes_seen == ["hq-mobile-dialog"]
