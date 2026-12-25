"""Reusable split-view UI login and controller polling helpers for E2E/demo tests.

Notes/Architectural Intent:
    Centralizes ``login_as``, ``wait_for_node``, and ``wait_for_run_done`` so
    office chapters and future cross-surface tests share a single set of
    Playwright/HTTPX helpers instead of duplicating them per test file.
"""

from __future__ import annotations

import time
from typing import Any

import httpx
from hexaqual.adapters.testing import SplitViewNarrator
from playwright.sync_api import expect

from tests.e2e.conftest import E2E_ADMIN_TOKEN


def login_as(
    narrator: SplitViewNarrator,
    username: str,
    password: str,
) -> None:
    """Sign into the Hexaqueue Dashboard inside a ``SplitViewNarrator`` UI pane.

    Args:
        narrator: Active ``SplitViewNarrator`` attached to the dashboard iframe.
        username: Principal username to authenticate as.
        password: Account password.
    """
    ui = narrator.ui_frame
    expect(ui.get_by_text("Hexaqueue Operator Sign In")).to_be_visible(timeout=15000)
    narrator.fill(
        ui.get_by_label("Username"),
        username,
        caption=f"Signing into Dashboard as {username}",
    )
    narrator.fill(ui.get_by_label("Web Password / CI Token"), password)
    narrator.click(ui.get_by_role("button", name="Sign in to Hexaqueue Dashboard"))
    expect(ui.get_by_text("Hexaqueue Operator Console")).to_be_visible(timeout=15000)


def wait_for_node(
    server_url: str,
    worker_id: str,
    *,
    admin_token: str = E2E_ADMIN_TOKEN,
    timeout: float = 15.0,
) -> None:
    """Poll the controller API until ``worker_id`` is registered.

    Args:
        server_url: Base URL of the running ``hexaqueue-server`` instance.
        worker_id: Expected worker identifier.
        admin_token: Admin token sent in ``X-Hexaqueue-Admin-Token``.
        timeout: Maximum seconds to poll before raising ``AssertionError``.

    Raises:
        AssertionError: If ``worker_id`` does not register within ``timeout``.
    """
    deadline = time.monotonic() + timeout
    headers = {"X-Hexaqueue-Admin-Token": admin_token}
    while time.monotonic() < deadline:
        resp = httpx.get(f"{server_url}/v1/nodes", headers=headers, timeout=5.0)
        if resp.status_code == 200:
            nodes = resp.json()
            node_ids = {
                str(n.get("worker_id") or n.get("id") or "")
                for n in (nodes if isinstance(nodes, list) else nodes.get("nodes", []))
            }
            if worker_id in node_ids:
                return
        time.sleep(0.25)
    msg = f"Timed out waiting for worker {worker_id!r} to register"
    raise AssertionError(msg)


def wait_for_run_done(
    server_url: str,
    run_id: str,
    *,
    admin_token: str = E2E_ADMIN_TOKEN,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Poll the controller API until ``run_id`` reaches the ``DONE`` state.

    Args:
        server_url: Base URL of the running ``hexaqueue-server`` instance.
        run_id: Target run identifier.
        admin_token: Admin token sent in ``X-Hexaqueue-Admin-Token``.
        timeout: Maximum seconds to poll before raising ``AssertionError``.

    Returns:
        JSON payload returned by ``GET /v1/runs/{run_id}``.

    Raises:
        AssertionError: If ``run_id`` does not reach ``DONE`` within ``timeout``.
    """
    deadline = time.monotonic() + timeout
    headers = {"X-Hexaqueue-Admin-Token": admin_token}
    while time.monotonic() < deadline:
        resp = httpx.get(f"{server_url}/v1/runs/{run_id}", headers=headers, timeout=5.0)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("state") == "DONE":
                return data
        time.sleep(0.25)
    msg = f"Timed out waiting for run {run_id!r} to complete"
    raise AssertionError(msg)


def switch_view_and_wait(
    narrator: SplitViewNarrator,
    switch_button_name: str,
    ready_locator: Any,
    *,
    caption: str | None = None,
    timeout_ms: int = 20000,
) -> None:
    """Click a dashboard view tab and wait reliably for its target element.

    Retries the tab click once if NiceGUI's background websocket re-render
    swallows the initial click before the panel swaps.

    Args:
        narrator: Active ``SplitViewNarrator`` attached to the dashboard iframe.
        switch_button_name: Accessible name of the view-switcher button.
        ready_locator: Playwright locator expected to be visible after switching.
        caption: Optional narration caption for the tab switch.
        timeout_ms: Maximum wait time in milliseconds for ``ready_locator``.
    """
    ui = narrator.ui_frame
    switch_btn = ui.get_by_role("button", name=switch_button_name)
    if caption is not None:
        narrator.click(switch_btn, caption=caption)
    else:
        narrator.click(switch_btn)

    half_timeout = max(timeout_ms // 2, 3000)
    try:
        expect(ready_locator).to_be_visible(timeout=half_timeout)
    except AssertionError:
        # Retry once in case a background refresh swapped the button mid-click.
        switch_btn.click()
        expect(ready_locator).to_be_visible(timeout=timeout_ms)


__all__ = [
    "login_as",
    "switch_view_and_wait",
    "wait_for_node",
    "wait_for_run_done",
]
