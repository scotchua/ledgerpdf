"""Exercise transient viewport and page-pinned reading guides in hidden Electron.

An optional editable binder path keeps the original manual invocation working.
Without one, generate a disposable six-page synthetic PDF and open it as a binder.
"""
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import time
from tempfile import TemporaryDirectory

from lib.hidden_cdp import hidden_electron


APP = Path(__file__).resolve().parents[1]


def check_ruler(page):
    cdp = page.context.new_cdp_session(page)
    cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 1})
    toggle = page.get_by_role("button", name="Reading ruler", exact=True)
    toggle.click()
    slider = page.get_by_role("slider", name="Reading ruler position")
    scroller = page.locator(".sheet-scroll")
    bar = page.locator(".reading-ruler-line")
    initial_page = page.locator(".pagenum").input_value()
    # Detect a leaked arrow even at the first or last page where a page turn
    # would be a no-op. App's own page-navigation listener also lives on window.
    page.evaluate("""() => {
      window.rulerTestArrowEvents = 0;
      window.addEventListener('keydown', event => {
        if (event.key === 'ArrowUp' || event.key === 'ArrowDown') window.rulerTestArrowEvents++;
      });
    }""")
    slider.focus()
    slider.press("End")
    assert slider.get_attribute("aria-valuenow") == "100"
    slider.press("ArrowUp")
    assert slider.get_attribute("aria-valuenow") == "99"
    slider.press("ArrowDown")
    assert slider.get_attribute("aria-valuenow") == "100"
    assert page.evaluate("() => window.rulerTestArrowEvents") == 0
    assert page.locator(".pagenum").input_value() == initial_page
    slider.press("Home")
    assert slider.get_attribute("aria-valuenow") == "0"
    slider.press("PageDown")
    slider.press("PageDown")
    assert slider.get_attribute("aria-valuenow") == "20"
    page.wait_for_timeout(200)  # Allow Chromium's compositor hit map to catch up with keyboard movement.

    box = slider.bounding_box()
    track = page.locator(".reading-ruler-track").bounding_box()
    assert box["width"] >= 44 and box["height"] >= 44
    assert box["x"] + box["width"] <= scroller.bounding_box()["x"] + scroller.bounding_box()["width"] - 16
    page.evaluate("""() => {
      window.rulerTouchTrace = [];
      document.addEventListener('touchstart', e => window.rulerTouchTrace.push({
        target:e.target?.className, x:e.touches[0]?.clientX, y:e.touches[0]?.clientY
      }), {once:true});
    }""")
    x, y = round(box["x"] + box["width"] / 2), round(box["y"] + box["height"] / 2)
    dest = round(track["y"] + track["height"] * 0.58)
    for action, points in [("touchStart", [{"x": x, "y": y}]),
                           ("touchMove", [{"x": x, "y": dest}]), ("touchEnd", [])]:
        cdp.send("Input.dispatchTouchEvent", {"type": action, "touchPoints": points})
        page.wait_for_timeout(60)
    cdp.detach()
    position = int(slider.get_attribute("aria-valuenow"))
    assert 56 <= position <= 60, (position, page.evaluate("() => window.rulerTouchTrace"), box, track,
                                  page.evaluate("""({x,y}) => {
                                    const e=document.elementFromPoint(x,y), b=document.querySelector('.reading-ruler-handle');
                                    return {hit:e?.className, handle: [getComputedStyle(b).pointerEvents,getComputedStyle(b).zIndex]};
                                  }""", {"x":x,"y":y}))

    # The line is transparent to hits across the paper. Its handle alone owns input.
    assert bar.evaluate("""line => {
      const b = line.getBoundingClientRect();
      const hit = document.elementFromPoint(b.left + b.width / 2, b.bottom - 2);
      return hit && !!hit.closest('.sheet-scroll');
    }""")
    scroller.evaluate("sheet => { sheet.scrollTop = 0; }")
    assert scroller.evaluate("sheet => sheet.scrollTop") == 0
    before = bar.bounding_box()["y"]
    slider.hover()
    page.mouse.wheel(0, 150)
    deadline = time.monotonic() + 3
    while scroller.evaluate("sheet => sheet.scrollTop") == 0:
        if time.monotonic() >= deadline:
            raise AssertionError("The document did not scroll under the ruler")
        page.wait_for_timeout(40)
    assert abs(bar.bounding_box()["y"] - before) < 1

    toggle.click()
    assert not slider.is_visible()
    toggle.click()
    assert int(slider.get_attribute("aria-valuenow")) == position
    toggle.click()



def _pin_snapshot(page):
    return page.evaluate("""() => {
      const guide = document.querySelector('.pinned-reading-guide');
      if (!guide) return null;
      const slot = guide.closest('.page-slot');
      const outer = slot.getBoundingClientRect();
      const rect = guide.getBoundingClientRect();
      const fraction = guide.dataset.axis === 'y'
        ? (rect.top + rect.height / 2 - outer.top) / outer.height
        : (rect.left + rect.width / 2 - outer.left) / outer.width;
      return { pageId: guide.dataset.pageId, axis: guide.dataset.axis,
        physicalAxis: guide.dataset.physicalAxis,
        physicalFraction: Number(guide.dataset.physicalFraction),
        fraction, rotation: Number(guide.dataset.pinnedRotation) };
    }""")


def _guide_visible(page):
    return page.evaluate("""() => {
      const guide = document.querySelector('.pinned-reading-guide');
      const viewport = document.querySelector('.sheet-scroll')?.getBoundingClientRect();
      if (!guide || !viewport) return false;
      const r = guide.getBoundingClientRect();
      return r.left < viewport.right && r.right > viewport.left &&
        r.top < viewport.bottom && r.bottom > viewport.top;
    }""")


def _assert_slot_matches_canvas(page, page_id):
    page.wait_for_function("""id => {
      const slot = [...document.querySelectorAll('.page-slot')].find(item => item.dataset.pageId === id);
      return !!slot?.querySelector('canvas.sheet[style*="width"]');
    }""", arg=page_id)
    assert page.evaluate("""id => {
      const slot = [...document.querySelectorAll('.page-slot')].find(item => item.dataset.pageId === id);
      const canvas = slot?.querySelector('canvas.sheet');
      if (!canvas) return false;
      const a=slot.getBoundingClientRect(), b=canvas.getBoundingClientRect();
      return Math.abs(a.width-b.width)<=2 && Math.abs(a.height-b.height)<=2;
    }""", page_id), "page slot and rendered canvas dimensions differ"


def check_pin(page):
    toggle = page.get_by_role("button", name="Reading ruler", exact=True)
    toggle.click()
    slider = page.get_by_role("slider", name="Reading ruler position")
    scroller = page.locator(".sheet-scroll")
    scroller.evaluate("sheet => { sheet.scrollTop = 0; sheet.scrollLeft = 0; }")
    slider.focus()
    slider.press("Home")
    for _ in range(4):
        slider.press("PageDown")
    assert slider.get_attribute("aria-valuenow") == "40"
    original_status = page.locator(".statusbar .muted").inner_text()
    original_marks = page.locator(".thumb-mark").count()
    pin = page.get_by_role("button", name="Pin row", exact=True)
    pin_box = pin.bounding_box()
    assert pin_box["width"] >= 44 and pin_box["height"] >= 44
    pin.click()
    guide = page.locator(".pinned-reading-guide")
    guide.wait_for()
    initial = _pin_snapshot(page)
    assert initial and initial["axis"] == initial["physicalAxis"] == "y"
    assert initial["rotation"] == 0 and 0 < initial["fraction"] < 1
    assert abs(initial["fraction"] - .5) > .05
    _assert_slot_matches_canvas(page, initial["pageId"])
    assert abs(initial["fraction"] - initial["physicalFraction"]) < .003
    assert page.locator(".statusbar .muted").inner_text() == original_status
    assert page.locator(".thumb-mark").count() == original_marks

    # Go must cancel an active Find result on another page through App's
    # ordinary goto path before returning to the pinned physical row.
    page.locator('.binder-find-trigger').click()
    panel = page.locator('.binder-find-panel')
    panel.locator('input[aria-label="Find in binder"]').fill('Row 5 on page 4')
    hit = panel.locator('.binder-find-result').filter(has_text='Row 5 on page 4')
    hit.wait_for(timeout=30000)
    hit.click()
    page.locator('.binder-find-highlight').wait_for(timeout=15000)
    assert page.locator('.pagenum').input_value() == '4'
    page.get_by_role('button', name='Go to pinned row').click()
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '1' && !document.querySelector('.binder-find-highlight')")
    assert _guide_visible(page)
    panel.locator('.binder-find-close').click()
    page.wait_for_timeout(180)  # The Find panel closes and the pageview remeasures its fit width.

    # Align the 16px physical inter-page gap with the visible ruler.
    page.evaluate("""() => {
      const sheet=document.querySelector('.sheet-scroll');
      const first=document.querySelector('.page-slot');
      const track=document.querySelector('.reading-ruler-track').getBoundingClientRect();
      const lineY=track.top + track.height * .4;
      sheet.scrollTop += first.getBoundingClientRect().bottom + 8 - lineY;
    }""")
    page.wait_for_function("""() => {
      const track=document.querySelector('.reading-ruler-track').getBoundingClientRect();
      const lineY=track.top + track.height * .4;
      return ![...document.querySelectorAll('.page-slot')]
        .some(slot => { const box=slot.getBoundingClientRect(); return box.top<=lineY && lineY<=box.bottom; });
    }""")
    pin.click()
    assert "between pages" in page.locator(".reading-ruler-status").inner_text()
    assert _pin_snapshot(page)["pageId"] == initial["pageId"]
    slider.focus()
    slider.press("ArrowDown")
    assert "between pages" not in page.locator(".reading-ruler-status").inner_text()

    scroller.evaluate("sheet => { sheet.scrollTop = sheet.scrollHeight; }")
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '6'")
    assert not _guide_visible(page)
    go = page.get_by_role("button", name="Go to pinned row")
    unpin = page.get_by_role("button", name="Unpin", exact=True)
    for control in (go, unpin):
        box = control.bounding_box()
        assert box["width"] >= 44 and box["height"] >= 44
    # Two ordinary UI handlers in one task: a later page command wins over a
    # pending pin return and must not be suppressed by its arrival guard.
    page.evaluate("""() => {
      document.querySelector('.reading-ruler-controls button:nth-child(2)').click();
      document.querySelector('.pagenav button:first-child').click();
    }""")
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '5'")
    page.wait_for_timeout(100)
    assert page.locator('.pagenum').input_value() == '5'
    go.click()
    page.wait_for_function("""() => {
      const g = document.querySelector('.pinned-reading-guide')?.getBoundingClientRect();
      const v = document.querySelector('.sheet-scroll')?.getBoundingClientRect();
      return g && v && g.top < v.bottom && g.bottom > v.top;
    }""")
    assert _guide_visible(page)

    # Zoom changes the slot geometry, never the saved physical fraction.
    page.locator('.zoom button[title^="Zoom in"]').click()
    _assert_slot_matches_canvas(page, initial["pageId"])
    enlarged = _pin_snapshot(page)
    assert enlarged["pageId"] == initial["pageId"]
    assert abs(enlarged["physicalFraction"] - initial["physicalFraction"]) < 0.000001
    assert abs(enlarged["fraction"] - initial["fraction"]) < .003
    page.locator('.zoom button[title^="Zoom out"]').click()

    # Rotating the page turns a physical horizontal row into a vertical line,
    # then reverses it at 180 degrees; the ID and physical fraction stay put.
    thumb = page.locator(f'.rail .thumb[data-page-id="{initial["pageId"]}"]')
    thumb.click()
    rotate = page.locator('button[title^="Rotate right"]')
    rotate.click()
    _assert_slot_matches_canvas(page, initial["pageId"])
    turned = _pin_snapshot(page)
    assert turned["axis"] == "x" and abs(turned["fraction"] - (1 - initial["physicalFraction"])) < .003
    rotate.click()
    _assert_slot_matches_canvas(page, initial["pageId"])
    upside = _pin_snapshot(page)
    assert upside["axis"] == "y" and abs(upside["fraction"] - (1 - initial["physicalFraction"])) < .003
    rotate.click()
    _assert_slot_matches_canvas(page, initial["pageId"])
    quarter = _pin_snapshot(page)
    assert quarter["axis"] == "x" and abs(quarter["fraction"] - initial["physicalFraction"]) < .003
    rotate.click()
    _assert_slot_matches_canvas(page, initial["pageId"])
    assert _pin_snapshot(page)["axis"] == "y"

    toggle.click()
    assert guide.count() == 0
    toggle.click()
    guide.wait_for()

    page.get_by_role("button", name="Move selected pages later").click()
    assert _pin_snapshot(page)["pageId"] == initial["pageId"]
    assert "binder page 2" in page.locator(".reading-ruler-status").inner_text()
    go.click()
    assert _guide_visible(page)

    unpin.click()
    assert guide.count() == 0 and go.count() == 0
    page.wait_for_function("() => document.activeElement?.textContent?.trim() === 'Pin row'")
    assert "unsaved changes" in page.locator(".statusbar .muted").inner_text()
    slider.focus()
    slider.press("Home")
    for _ in range(4):
        slider.press("PageDown")
    pin.click()
    guide.wait_for()
    assert _pin_snapshot(page)["pageId"] == initial["pageId"]

    # Deleting the pinned page drops only the transient pin. Existing saved
    # marks were unaffected even while the fixture's page order was edited.
    page.locator('button[title^="Delete (undoable)"]').click()
    assert guide.count() == 0 and go.count() == 0 and unpin.count() == 0
    assert page.locator(".thumb-mark").count() <= original_marks
    assert "Pinned page was removed" in page.locator(".reading-ruler-status").inner_text()
    toggle.click()


def check_same_page_highlights(page):
    page.locator('.page-slot').first.wait_for(timeout=30000)
    page.get_by_role('button', name='Reading ruler', exact=True).click()
    slider = page.get_by_role('slider', name='Reading ruler position')
    slider.focus()
    slider.press('Home')
    for _ in range(4):
        slider.press('PageDown')
    page.get_by_role('button', name='Pin row', exact=True).click()
    guide = page.locator('.pinned-reading-guide')
    guide.wait_for()
    tape = page.locator('.tape').first
    tape.wait_for(timeout=15000)
    tape.click(position={'x': 10, 'y': 10})
    page.locator('.keypad .kp-source-button').first.click()
    page.locator('.source-highlight').wait_for(timeout=15000)
    assert page.locator('.pagenum').input_value() == '1'
    page.get_by_role('button', name='Go to pinned row').click()
    page.wait_for_function("() => !document.querySelector('.source-highlight')")
    assert _guide_visible(page) and page.locator('.pagenum').input_value() == '1'

    page.locator('.binder-find-trigger').click()
    panel = page.locator('.binder-find-panel')
    panel.locator('input[aria-label="Find in binder"]').fill('Comparative receipt')
    result = panel.locator('.binder-find-result').filter(has_text='Comparative receipt')
    result.wait_for(timeout=30000)
    result.click()
    page.locator('.binder-find-highlight').wait_for(timeout=15000)
    assert page.locator('.pagenum').input_value() == '1'
    page.get_by_role('button', name='Go to pinned row').click()
    page.wait_for_function("() => !document.querySelector('.binder-find-highlight')")
    assert _guide_visible(page) and page.locator('.pagenum').input_value() == '1'


def make_source_highlight_fixture(root):
    source = root / 'source-rows.pdf'
    output = root / 'source-pin.pdf'
    generator = """
from reportlab.pdfgen.canvas import Canvas
import sys
c=Canvas(sys.argv[1], pagesize=(612,792), invariant=1)
for label,y in [('Current receipt',590),('Comparative receipt',530)]:
    c.drawString(64,y,label)
    c.drawRightString(475,y,'8,175.00')
c.save()
"""
    subprocess.run([str(APP.parent / 'engine/.venv/bin/python'), '-c', generator, str(source)],
                   cwd=APP, check=True, capture_output=True)
    subprocess.run(['npm', 'run', 'build:mcp'], cwd=APP, check=True, capture_output=True)
    subprocess.run(['node', str(APP / 'scripts/verify-evidence-navigation-fixture.mjs'),
                    str(source), str(output)], cwd=APP, check=True, capture_output=True)
    return output


if __name__ == "__main__":
    with TemporaryDirectory(prefix="ledgerpdf-ruler-") as output:
        root = Path(output)
        fixture = root / "input.pdf"
        if len(sys.argv) > 1:
            source = Path(sys.argv[1]).resolve(strict=True)
            shutil.copyfile(source, fixture)
        else:
            generator = """
from reportlab.pdfgen.canvas import Canvas
from pathlib import Path
import sys
output = Path(sys.argv[1])
sizes = [(612, 792), (480, 680), (720, 540), (520, 760), (680, 580), (560, 720)]
canvas = Canvas(str(output), pagesize=sizes[0], invariant=1)
for number in range(1, 7):
    canvas.setPageSize(sizes[number-1])
    canvas.setFont('Helvetica', 18)
    canvas.drawString(65, 700, f'Synthetic reading page {number}')
    for row in range(12):
        canvas.setFont('Helvetica', 10)
        canvas.drawString(65, 660 - 40 * row, f'Row {row + 1} on page {number}')
    canvas.showPage()
canvas.save()
"""
            subprocess.run([str(APP.parent / "engine/.venv/bin/python"), "-c", generator, str(fixture)],
                           cwd=APP, check=True, capture_output=True)
        original = hashlib.sha256(fixture.read_bytes()).hexdigest()
        with hidden_electron(APP, fixture, root / "profile") as renderer:
            renderer.locator(".page-slot").first.wait_for(timeout=30000)
            renderer.wait_for_function("() => document.querySelector('.statusbar .muted')?.textContent?.includes('saved')", timeout=30000)
            assert renderer.locator(".page-slot").count() >= 3, "Use a binder with at least three pages"
            check_ruler(renderer)
            check_pin(renderer)
        assert hashlib.sha256(fixture.read_bytes()).hexdigest() == original
        linked = make_source_highlight_fixture(root)
        linked_original = hashlib.sha256(linked.read_bytes()).hexdigest()
        with hidden_electron(APP, linked, root / 'linked-profile') as renderer:
            check_same_page_highlights(renderer)
        assert hashlib.sha256(linked.read_bytes()).hexdigest() == linked_original
        if len(sys.argv) > 1:
            assert source.read_bytes() == fixture.read_bytes()
    print("PASS ruler pin: viewport/touch, gaps, zoom, rotations, reorder, deletion, cross-page Find, same-page source/Find highlights, unchanged PDFs.")
