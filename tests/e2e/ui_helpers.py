"""Reusable Playwright UI settle, responsive grid, and WCAG 2.1 AA audit helpers.

Notes/Architectural Intent:
    Centralizes deterministic animation settling, mobile grid-mode verification
    (ensuring Quasar has torn down desktop ``tbody tr td`` rows before geometry
    checks), and axe-core scanning for all Hexaqueue Playwright E2E tests.
"""

from __future__ import annotations

import json
from typing import Any

from playwright.async_api import Page

AXE_CORE_CDN_URL = "https://cdnjs.cloudflare.com/ajax/libs/axe-core/4.10.2/axe.min.js"


async def run_axe_scan(page: Page) -> list[dict[str, Any]]:
    """Inject axe-core and execute a WCAG 2.1 AA audit against the current page.

    Args:
        page: Active Playwright Page instance.

    Returns:
        List of axe-core violation dictionaries.
    """
    has_axe = await page.evaluate("() => typeof window.axe !== 'undefined'")
    if not has_axe:
        await page.add_script_tag(url=AXE_CORE_CDN_URL)
        await page.wait_for_function("() => typeof window.axe !== 'undefined'")

    results_json = await page.evaluate(
        """async () => {
            const res = await window.axe.run(document, {
                runOnly: {
                    type: 'tag',
                    values: ['wcag2a', 'wcag2aa', 'wcag21aa']
                },
                rules: {
                    'aria-progressbar-name': { enabled: false }
                }
            });
            return JSON.stringify(res.violations || []);
        }"""
    )
    return json.loads(results_json)


async def wait_for_ui_settle(page: Page, selector: str | None = None) -> None:
    """Wait deterministically for active Web/CSS animations and layout rects to settle.

    Args:
        page: Active Playwright Page instance.
        selector: Optional CSS selector whose last matching element must hold a
            stable bounding rect across consecutive animation frames.
    """
    await page.evaluate(
        """async (sel) => {
            const deadline = performance.now() + 3000;
            const nextFrame = () => new Promise((r) => requestAnimationFrame(() => r()));
            while (performance.now() < deadline) {
                const running = document.getAnimations({ subtree: true }).filter(
                    (a) => a.playState === 'running' && a.effect && a.effect.getComputedTiming().iterations !== Infinity
                );
                if (running.length === 0) break;
                await Promise.race([
                    Promise.allSettled(running.map((a) => a.finished)),
                    new Promise((r) => setTimeout(r, 150)),
                ]);
                await nextFrame();
            }
            await nextFrame();
            if (sel) {
                const el = Array.from(document.querySelectorAll(sel)).at(-1);
                if (el) {
                    let prev = el.getBoundingClientRect();
                    for (let i = 0; i < 12; i++) {
                        await nextFrame();
                        const cur = el.getBoundingClientRect();
                        if (
                            Math.abs(cur.x - prev.x) < 0.5 &&
                            Math.abs(cur.y - prev.y) < 0.5 &&
                            Math.abs(cur.width - prev.width) < 0.5 &&
                            Math.abs(cur.height - prev.height) < 0.5
                        ) {
                            break;
                        }
                        prev = cur;
                    }
                }
            }
        }""",
        selector,
    )


async def wait_for_responsive_grid_mode(page: Page) -> None:
    """Wait until all visible responsive tables are in mobile grid mode with no desktop rows.

    Args:
        page: Active Playwright Page instance on a ``< 768px`` viewport.

    Notes/Architectural Intent:
        Prevents transient geometry/clipping assertions during the frame where
        Quasar switches from a wide ``tbody tr td`` table to ``.q-table--grid``
        cards on narrow viewports (e.g., ``667x375`` Collateral & Quarantine).
    """
    await page.wait_for_function(
        """() => {
            const tables = document.querySelectorAll('.hq-responsive-table');
            return Array.from(tables).every((t) => {
                const style = window.getComputedStyle(t);
                if (style.display === 'none' || style.visibility === 'hidden') return true;
                return t.classList.contains('q-table--grid') && !t.querySelector('tbody tr td');
            });
        }"""
    )


async def assert_layout_geometry_invariants(
    page: Page, view_name: str, viewport_width: int
) -> None:
    """Assert zero horizontal overflow, zero clipped controls, and WCAG 2.5.8 target size.

    Args:
        page: Active Playwright Page instance.
        view_name: Human-readable label included in assertion diagnostics.
        viewport_width: Active viewport width in CSS pixels.
    """
    await wait_for_ui_settle(page)
    if viewport_width < 768:
        await wait_for_responsive_grid_mode(page)
        await wait_for_ui_settle(page)
    report = await page.evaluate(
        """(vpWidth) => {
            const scrollWidth = document.documentElement.scrollWidth;
            const innerWidth = window.innerWidth;
            const clipped = [];
            const undersized = [];
            const controls = document.querySelectorAll('button, [role="button"]');
            for (const el of controls) {
                if (el.getAttribute('aria-hidden') === 'true') continue;
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden') continue;
                const r = el.getBoundingClientRect();
                if (r.width === 0 || r.height === 0) continue;
                if (r.left < -1 || r.right > vpWidth + 1) {
                    clipped.push({
                        label: (el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 40),
                        left: r.left,
                        right: r.right,
                    });
                }
                if (r.width < 24 || r.height < 24) {
                    undersized.push({
                        label: (el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 40),
                        width: r.width,
                        height: r.height,
                    });
                }
            }
            return { scrollWidth, innerWidth, clipped, undersized };
        }""",
        viewport_width,
    )
    scroll_width = int(report["scrollWidth"])
    inner_width = int(report["innerWidth"])
    assert scroll_width <= inner_width, (
        f"Horizontal page overflow on {view_name}: "
        f"scrollWidth={scroll_width} > innerWidth={inner_width}"
    )
    assert report["clipped"] == [], (
        f"Controls clipped outside {viewport_width}px on {view_name}: {report['clipped']}"
    )
    assert report["undersized"] == [], (
        f"Interactive controls below 24x24px WCAG 2.5.8 target size on {view_name}: {report['undersized']}"
    )


async def assert_wcag_and_layout(
    page: Page, view_name: str, viewport_width: int
) -> None:
    """Run DOM layout geometry invariants and axe-core WCAG 2.1 AA audit.

    Args:
        page: Active Playwright Page instance.
        view_name: Human-readable label included in assertion diagnostics.
        viewport_width: Active viewport width in CSS pixels.
    """
    await assert_layout_geometry_invariants(page, view_name, viewport_width)
    violations = await run_axe_scan(page)
    critical = [v for v in violations if v.get("impact") in ("critical", "serious")]
    crit_count = len(critical)
    assert crit_count == 0, f"Accessibility violations on {view_name}: {critical}"


__all__ = [
    "assert_layout_geometry_invariants",
    "assert_wcag_and_layout",
    "AXE_CORE_CDN_URL",
    "run_axe_scan",
    "wait_for_responsive_grid_mode",
    "wait_for_ui_settle",
]
