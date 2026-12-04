"""Opt-in hidden Electron verification of the real mark navigator.

Run from the checkout root under spike/check_background_verification.py with
PYTHONPATH pointing at the main checkout's app/scripts (for lib.hidden_cdp).
"""
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from lib.hidden_cdp import hidden_electron


APP = Path(__file__).resolve().parents[1]


def selected_center_visible(page):
    return page.evaluate("""() => {
      const scroller = document.querySelector('.sheet-scroll');
      const mark = document.querySelector('.mark.is-selected');
      if (!scroller || !mark) return false;
      const viewport = scroller.getBoundingClientRect();
      const rect = mark.getBoundingClientRect();
      const x = (rect.left + rect.right) / 2;
      const y = (rect.top + rect.bottom) / 2;
      return x >= viewport.left + 3 && x <= viewport.right - 3 &&
        y >= viewport.top + 3 && y <= viewport.bottom - 3;
    }""")


def normalized_anchor_visible(page, location):
    return page.evaluate("""location => {
      const viewport = document.querySelector('.sheet-scroll').getBoundingClientRect();
      const slot = [...document.querySelectorAll('.page-slot')]
        .find(node => node.dataset.pageId === location.pageId);
      const box = slot.getBoundingClientRect();
      const x = box.left + location.nx * box.width;
      const y = box.top + location.ny * box.height;
      return x >= viewport.left && x <= viewport.right &&
        y >= viewport.top && y <= viewport.bottom;
    }""", location)


def open_navigator(page):
    panel = page.locator(".mark-navigator")
    toggle = page.locator(".mark-navigator-toggle")
    if not toggle.is_visible():
        page.locator(".legendmenu > button").click()
    if not panel.is_visible():
        toggle.click()
    assert panel.is_visible()
    return panel


def check(page, fixture):
    page.wait_for_function("""() => {
      const text = document.querySelector('.statusbar .muted')?.textContent || '';
      return text.includes('synthetic-mark-navigation.pdf') && text.includes(' · saved');
    }""", timeout=30000)
    status = page.locator(".statusbar .muted").inner_text()
    assert "saved" in status and "unsaved changes" not in status, status
    for _ in range(11):
        page.locator('.zoom button[title^="Zoom in"]').click()
    assert page.locator(".zoom-pct").inner_text() == "800%"

    navigator = open_navigator(page)
    assert navigator.is_visible()
    results = navigator.locator(".mark-navigator-results button")
    assert results.count() == fixture["count"], results.count()
    # The final item remains selectable even with more than 100 marks.
    assert "Binder page 6" in results.last.inner_text()
    navigator.locator("select").select_option("GL")
    assert results.count() == 3
    controls = navigator.locator(".mark-navigator-controls")
    for button in [page.locator(".mark-navigator-toggle"),
                   controls.get_by_role("button", name="Previous"),
                   controls.get_by_role("button", name="Next"), results.last]:
        box = button.bounding_box()
        assert box and box["height"] >= 44, box
    assert navigator.locator("select").bounding_box()["height"] >= 44

    next_button = controls.get_by_role("button", name="Next")
    previous_button = controls.get_by_role("button", name="Previous")
    page.locator(".sheet-scroll").evaluate("element => element.scrollLeft = element.scrollWidth")
    next_button.click()
    assert navigator.is_visible()
    assert page.locator(f'[data-inspector-id="{fixture["first"]["id"]}"]').count() > 0
    assert "1 of 3" in controls.inner_text()
    assert selected_center_visible(page), "left-edge mark was not revealed from the opposite edge"
    assert page.evaluate("""pageId => {
      const slot = [...document.querySelectorAll('.page-slot')].find(node => node.dataset.pageId === pageId);
      const viewport = document.querySelector('.sheet-scroll').getBoundingClientRect();
      return slot.getBoundingClientRect().left >= viewport.left - 1;
    }""", fixture["first"]["pageId"]), "zoomed page is clipped on the left"
    page.locator(".sheet-scroll").evaluate("element => element.scrollLeft = 0")
    next_button.click()
    assert navigator.is_visible()
    assert page.locator(f'[data-inspector-id="{fixture["middle"]["id"]}"]').count() > 0
    assert "2 of 3" in controls.inner_text()
    assert selected_center_visible(page), "middle-page right-edge mark was not revealed"
    page.locator(".sheet-scroll").evaluate("element => element.scrollLeft = 0")
    next_button.click()
    assert navigator.is_visible()
    assert page.locator(f'[data-inspector-id="{fixture["last"]["id"]}"]').count() > 0
    assert "3 of 3" in controls.inner_text()
    assert page.locator(".pagenum").input_value() == "6"
    page.locator(".mark.is-selected").wait_for(timeout=10000)
    assert selected_center_visible(page), "far-edge selected mark is outside the viewport"
    assert page.locator(".marklayer.is-armed").count() == 0
    assert "Last page far edge" in results.last.inner_text()
    previous_button.click()
    assert navigator.is_visible()
    assert page.locator(f'[data-inspector-id="{fixture["middle"]["id"]}"]').count() > 0
    assert selected_center_visible(page), "previous selected mark is outside the viewport"
    assert "2 of 3" in controls.inner_text()
    # A direct selection of a hit after the first hundred also reaches it.
    navigator.locator("select").select_option("")
    results.last.click()
    assert navigator.is_visible()
    assert page.locator(f'[data-inspector-id="{fixture["last"]["id"]}"]').count() > 0
    assert selected_center_visible(page)
    # Consume the reveal, move away manually, then change geometry. The old
    # request must not snap horizontally back to the mark.
    scroller = page.locator(".sheet-scroll")
    scroller.evaluate("element => element.scrollLeft = 0")
    page.wait_for_timeout(150)
    assert scroller.evaluate("element => element.scrollLeft") == 0
    page.locator('.zoom button[title^="Zoom out"]').click()
    page.wait_for_timeout(150)
    assert scroller.evaluate("element => element.scrollLeft") < 100, "zoom replayed an old mark reveal"
    scroller.evaluate("element => element.scrollTop = 0")
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '1'")
    scroller.evaluate("""element => {
      const last = [...element.querySelectorAll('.page-slot')].at(-1);
      element.scrollTop = last.offsetTop + 100;
      element.scrollLeft = 0;
    }""")
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '6'")
    page.wait_for_timeout(150)
    assert scroller.evaluate("element => element.scrollLeft") < 100, "revisiting replayed an old mark reveal"
    # Make the selected glyph unavailable to the reveal code. A one-pass reveal
    # must land from the page slot and consume its request without finding it.
    page.evaluate("""() => {
      const original = Element.prototype.querySelector;
      Element.prototype.querySelector = function(selector) {
        return selector === '.mark.is-selected' ? null : original.call(this, selector);
      };
      window.restoreMarkQuery = () => { Element.prototype.querySelector = original; };
      const style = document.createElement('style');
      style.id = 'hide-mark-glyphs';
      style.textContent = '.mark { display: none !important; }';
      document.head.appendChild(style);
    }""")
    navigator = open_navigator(page)
    navigator.locator("select").select_option("GL")
    navigator.get_by_role("button", name="Previous").click()
    assert page.locator(f'[data-inspector-id="{fixture["middle"]["id"]}"]').count() > 0
    assert normalized_anchor_visible(page, fixture["middle"])
    scroller.evaluate("element => element.scrollLeft = 0")
    page.locator('.zoom button[title^="Zoom out"]').click()
    page.wait_for_timeout(150)
    assert scroller.evaluate("element => element.scrollLeft") < 100, "unrendered glyph left a reveal pending"
    page.evaluate("""() => {
      window.restoreMarkQuery();
      document.querySelector('#hide-mark-glyphs').remove();
    }""")
    # A pre-armed tool stays exactly as it was. Navigation neither places a
    # mark nor changes the tool mode.
    tick = page.locator('.palette button[title^="Tick —"]')
    tick.click()
    assert "on" in (tick.get_attribute("class") or "").split()
    navigator = open_navigator(page)
    navigator.locator("select").select_option("GL")
    page.get_by_role("button", name="Next mark").click()
    assert "on" in (tick.get_attribute("class") or "").split()
    assert page.locator(f'[data-inspector-id="{fixture["last"]["id"]}"]').count() > 0
    after_status = page.locator(".statusbar .muted").inner_text()
    # The dirty flag compares serialized session state, including its journal,
    # with the saved state. A changed journal would make this read "unsaved changes".
    assert after_status == status, f"status changed on navigation: {status!r} -> {after_status!r}"


if __name__ == "__main__":
    subprocess.run(["npm", "run", "build:mcp"], cwd=APP, check=True, capture_output=True)
    with TemporaryDirectory(prefix="ledgerpdf-mark-nav-") as directory:
        output = Path(directory)
        binder = output / "synthetic-mark-navigation.pdf"
        fixture = json.loads(subprocess.run(["node", str(APP / "scripts/verify-mark-navigation-fixture.mjs"),
                                             str(binder)], cwd=APP, check=True, capture_output=True,
                                            text=True).stdout)
        original = hashlib.sha256(binder.read_bytes()).hexdigest()
        with hidden_electron(APP, binder, output / "profile") as renderer:
            check(renderer, fixture)
        assert hashlib.sha256(binder.read_bytes()).hexdigest() == original
    print("PASS hidden mark navigation: 113 marks, 3-page custom filter, opposite-edge reveal, one-time navigation, inspector, touch targets, read-only binder")
