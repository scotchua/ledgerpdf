"""Exercise the viewport reading ruler on a synthetic editable binder.

Run with the local Playwright Python and an editable fixture path.
"""
from pathlib import Path
import shutil
import sys
import time
from tempfile import TemporaryDirectory

from lib.hidden_cdp import hidden_electron


def check_ruler(page):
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

    box = slider.bounding_box()
    track = page.locator(".reading-ruler-track").bounding_box()
    assert box["width"] >= 44 and box["height"] >= 44
    assert box["x"] + box["width"] <= scroller.bounding_box()["x"] + scroller.bounding_box()["width"] - 16
    cdp = page.context.new_cdp_session(page)
    cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 1})
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    dest = track["y"] + track["height"] * 0.58
    for action, points in [("touchStart", [{"x": x, "y": y}]),
                           ("touchMove", [{"x": x, "y": dest}]), ("touchEnd", [])]:
        cdp.send("Input.dispatchTouchEvent", {"type": action, "touchPoints": points})
    cdp.detach()
    position = int(slider.get_attribute("aria-valuenow"))
    assert 56 <= position <= 60, position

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


if __name__ == "__main__":
    app = Path(__file__).resolve().parents[1]
    source = Path(sys.argv[1]).resolve(strict=True)
    with TemporaryDirectory(prefix="ledgerpdf-ruler-") as output:
        fixture = Path(output) / "input.pdf"
        shutil.copyfile(source, fixture)
        with hidden_electron(app, fixture, Path(output) / "profile") as renderer:
            check_ruler(renderer)
        assert source.read_bytes() == fixture.read_bytes()
    print("PASS touch drag, keyboard limits, transparent paper, scrolling, retained position and unchanged binder.")
