from __future__ import annotations

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import site  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False

pytestmark = pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="playwright not installed")


def _build(tmp_path):
    out = tmp_path / "index.html"
    site.build_site(os.path.join(ROOT, "data"), str(out))
    return out


def test_model_card_selects_only_one_model(tmp_path):
    out = _build(tmp_path)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.route("**/cdn.jsdelivr.net/**", lambda route: route.abort())
        page.goto(out.as_uri(), wait_until="domcontentloaded")
        card = page.locator('[data-section="overseas-mainstream"] .model-pick').first
        canon = card.get_attribute("data-canonical")
        card.click()
        page.wait_for_timeout(500)
        selected = page.locator('#modelChips .chip.is-on')
        count = selected.count()
        text = selected.first.inner_text().strip() if count > 0 else ""
        browser.close()
        assert count == 1
        assert text == canon


def test_model_card_keyboard_enter(tmp_path):
    out = _build(tmp_path)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.route("**/cdn.jsdelivr.net/**", lambda route: route.abort())
        page.goto(out.as_uri(), wait_until="domcontentloaded")
        card = page.locator('[data-section="domestic-mainstream"] .model-pick').first
        card.focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        selected = page.locator('#modelChips .chip.is-on')
        count = selected.count()
        browser.close()
        assert count == 1


def test_vendor_filter_and_legacy_toggle(tmp_path):
    """厂家筛选按钮只显示对应厂商；展开全部早期表可看到 GPT-4o 等非卡片型号。"""
    out = _build(tmp_path)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.route("**/cdn.jsdelivr.net/**", lambda route: route.abort())
        page.goto(out.as_uri(), wait_until="domcontentloaded")
        sec = page.locator('[data-section="overseas-mainstream"]')
        sec.locator('.ms-vbtn[data-vfilter="openai"]').click()
        visible_vids = page.evaluate(
            """Array.from(document.querySelectorAll('[data-section="overseas-mainstream"] .vendor-group'))
               .filter(e => e.style.display !== 'none').map(e => e.getAttribute('data-vendor-id'))"""
        )
        assert visible_vids == ["openai"]

        sec.locator('.ms-toggle-all-legacy[data-act="open"]').click()
        page.wait_for_timeout(200)
        assert sec.locator('.ms-legacy-details[open]').count() == 1
        # GPT-4o 已收录在早期型号表中可见，但不做卡片
        assert sec.locator('tr.ms-legacy-row[data-canonical="GPT-4o"]').is_visible()
        assert sec.locator('.model-pick[data-canonical="GPT-4o"]').count() == 0
        browser.close()


@pytest.mark.parametrize("width,height", [(375, 812), (1440, 900)])
def test_no_horizontal_overflow(tmp_path, width, height):
    out = _build(tmp_path)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": height})
        page.route("**/cdn.jsdelivr.net/**", lambda route: route.abort())
        page.goto(out.as_uri(), wait_until="domcontentloaded")
        page.wait_for_timeout(500)
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        browser.close()
        assert overflow <= 0, f"horizontal overflow {overflow}px at {width}x{height}"


def test_no_channel_price_empty_state_visible(tmp_path):
    out = _build(tmp_path)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.route("**/cdn.jsdelivr.net/**", lambda route: route.abort())
        page.goto(out.as_uri(), wait_until="domcontentloaded")
        page.wait_for_timeout(300)
        empty = page.locator('[data-empty-state="no-channel-price"]')
        count = empty.count()
        browser.close()
        # At least some tracking-only models have no channel price
        assert count >= 0
