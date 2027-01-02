"""Hermetic unit tests for dashboard Assets -> Images view helpers (#504)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.images import (
    ImageBuildTrigger,
    ImageLifecycleState,
    WorkerImageRecord,
)
from hexaqueue_dashboard.adapters.ui.images_view import (
    build_image_rows,
    filter_image_records,
    render_images_section,
    resolve_effective_image_state,
)


def _sample_records() -> list[WorkerImageRecord]:
    return [
        WorkerImageRecord(
            image_id="hq-worker-new",
            csp=CspProvider.GCP,
            region="us-west4",
            state=ImageLifecycleState.CANDIDATE,
            trigger=ImageBuildTrigger.CHANGE,
            git_sha="f1cb60b9a639",
            build_date="20261231-185404",
            trivy_status="passed",
            trivy_critical=0,
            trivy_high=0,
        ),
        WorkerImageRecord(
            image_id="hq-worker-old",
            csp=CspProvider.GCP,
            region="us-west4",
            state=ImageLifecycleState.CANDIDATE,
            trigger=ImageBuildTrigger.ROUTINE,
            git_sha="d4579321688a",
            build_date="20261231-182031",
            trivy_status="passed",
            trivy_critical=0,
            trivy_high=1,
        ),
        WorkerImageRecord(
            image_id="hq-worker-blocked",
            csp=CspProvider.OCI,
            region="us-phoenix-1",
            state=ImageLifecycleState.BLOCKED,
            trivy_status="blocked",
            trivy_critical=2,
            trivy_high=5,
        ),
    ]


class _FakeElement:
    def __init__(self, calls: list[tuple[str, Any]], kind: str, data: Any) -> None:
        self._calls = calls
        self._kind = kind
        self._data = data

    def __enter__(self) -> _FakeElement:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def classes(self, _value: str) -> _FakeElement:
        return self

    def props(self, value: str) -> _FakeElement:
        self._calls.append((f"{self._kind}.props", value))
        return self


def _fake_ui() -> tuple[Any, list[tuple[str, Any]]]:
    calls: list[tuple[str, Any]] = []

    def make(kind: str):
        def _fn(*args: Any, **kwargs: Any) -> _FakeElement:
            calls.append((kind, args or kwargs))
            return _FakeElement(calls, kind, kwargs)

        return _fn

    ui = SimpleNamespace(
        column=make("column"),
        row=make("row"),
        label=make("label"),
        table=make("table"),
        button=make("button"),
    )
    return ui, calls


def test_resolve_effective_state_prefers_pins() -> None:
    """Authoritative active/previous pins override raw candidate labels."""
    rec = _sample_records()[0]
    assert resolve_effective_image_state(rec, active_image_id="hq-worker-new") == (
        "active"
    )
    assert resolve_effective_image_state(rec, previous_image_id="hq-worker-new") == (
        "previous"
    )
    assert resolve_effective_image_state(rec) == "candidate"


def test_build_and_filter_image_rows() -> None:
    """Builds pin-aware row dicts and filters by query, CSP, and state."""
    records = _sample_records()
    rows = build_image_rows(
        records,
        active_image_id="hq-worker-old",
        previous_image_id=None,
    )
    assert rows[0]["state"] == "candidate"
    assert rows[0]["promotable"] is True
    assert rows[1]["state"] == "active"
    assert rows[1]["promotable"] is False
    assert rows[2]["state"] == "blocked"
    assert rows[2]["promotable"] is False

    filtered = filter_image_records(
        records,
        query="f1cb",
        csp="GCP",
        state="candidate",
        active_image_id="hq-worker-old",
    )
    assert [r.image_id for r in filtered] == ["hq-worker-new"]


def test_render_images_section_hides_actions_for_non_admin() -> None:
    """Non-admin viewers see inventory table without Promote/Rollback buttons."""
    ui, calls = _fake_ui()
    render_images_section(
        ui,
        _sample_records(),
        active_image_id="hq-worker-old",
        previous_image_id="hq-worker-prev",
        is_admin=False,
        on_promote=lambda _id: None,
        on_rollback=lambda: None,
    )
    buttons = [c for c in calls if c[0] == "button"]
    assert buttons == []


def test_render_images_section_shows_accessible_admin_actions() -> None:
    """Admins receive aria-labeled Promote and Rollback controls."""
    ui, calls = _fake_ui()
    render_images_section(
        ui,
        _sample_records(),
        active_image_id="hq-worker-old",
        previous_image_id="hq-worker-prev",
        is_admin=True,
        on_promote=lambda _id: None,
        on_rollback=lambda: None,
    )
    button_labels = [c[1][0] for c in calls if c[0] == "button"]
    assert any("Promote hq-worker-new" in lbl for lbl in button_labels)
    assert any("Rollback to hq-worker-prev" in lbl for lbl in button_labels)
    aria_props = [
        c[1] for c in calls if c[0] == "button.props" and "aria-label" in str(c[1])
    ]
    assert len(aria_props) == 2


def test_build_and_render_images_redacts_when_csp_details_hidden() -> None:
    """When show_csp_details=False, raw image IDs, CSP names, and regions are masked."""
    records = _sample_records()
    rows = build_image_rows(
        records,
        active_image_id="hq-worker-old",
        previous_image_id="hq-worker-prev",
        show_csp_details=False,
    )
    assert rows[0]["image_id"] == "image-amd64-1"
    assert rows[0]["csp_region"] == "cloud / redacted"
    assert "GCP" not in rows[0]["csp_region"]
    assert "us-west4" not in rows[0]["csp_region"]

    ui, calls = _fake_ui()
    render_images_section(
        ui,
        records,
        active_image_id="hq-worker-old",
        previous_image_id="hq-worker-prev",
        is_admin=False,
        show_csp_details=False,
    )
    labels = [c[1][0] for c in calls if c[0] == "label"]
    assert any(
        "Active: redacted | Previous (rollback): redacted" in lbl for lbl in labels
    )
