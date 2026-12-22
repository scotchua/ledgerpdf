"""Opt-in hidden Electron check: panning sideways across a zoomed spread keeps the reader's place.

Run from the checkout root with a Python that has Playwright, like
verify-mark-navigation-hidden.py.
"""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from lib.hidden_cdp import hidden_electron

APP = Path(__file__).resolve().parents[1]


def check(page):
    page.wait_for_function("""() => (document.querySelector('.statusbar .muted')?.textContent || '')
      .includes(' · saved')""", timeout=30000)
    page.locator(".two-page-toggle").click()
    for _ in range(11):
        page.locator('.zoom button[title^="Zoom in"]').click()
    scroller = page.locator(".sheet-scroll")

    def number():
        return page.locator(".pagenum").input_value()

    def place():
        page.wait_for_timeout(200)
        return scroller.evaluate("e => [Math.round(e.scrollLeft), Math.round(e.scrollTop)]")

    def move(slot=None, top=None):
        """Centre a page across the view, set the height, or both."""
        scroller.evaluate("""(e, to) => {
          if (to.slot !== null) {
            const page = e.querySelectorAll('.page-slot')[to.slot].getBoundingClientRect();
            const view = e.getBoundingClientRect();
            e.scrollLeft += (page.left + page.right) / 2 - (view.left + view.right) / 2;
          }
          if (to.top !== null) e.scrollTop = to.top;
        }""", {"slot": slot, "top": top})
        return place()

    # Start on the left page, part-way down.
    move(slot=0, top=0)
    assert number() == "1", number()
    start = move(top=125)
    assert start[1] == 125 and number() == "1", (start, number())

    # Across to the right page and back: the page changes, the height does not.
    across = move(slot=1)
    assert number() == "2", number()
    assert across[1] == 125, f"panning right moved the page vertically to {across[1]}"
    back = move(slot=0)
    assert number() == "1", number()
    assert back[1] == 125, f"panning left moved the page vertically to {back[1]}"

    # A real wheel gesture, not only a scripted offset.
    box = scroller.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    for _ in range(30):
        page.mouse.wheel(400, 0)
        page.wait_for_timeout(30)
        if number() == "2":
            break
    assert number() == "2", number()
    assert place()[1] == 125, f"a sideways wheel moved the page vertically to {place()[1]}"

    # Going to a page on purpose still lands on its top, across rows and back.
    field = page.locator(".pagenum")
    field.fill("5")
    field.press("Enter")
    fifth = place()
    assert number() == "5" and fifth[1] > 1000, (number(), fifth)
    field.fill("1")
    field.press("Enter")
    assert place()[1] == 0 and number() == "1", (number(), place())


if __name__ == "__main__":
    subprocess.run(["npm", "run", "build:mcp"], cwd=APP, check=True, capture_output=True)
    with TemporaryDirectory(prefix="ledgerpdf-spread-pan-") as directory:
        output = Path(directory)
        binder = output / "synthetic-mark-navigation.pdf"
        subprocess.run(["node", str(APP / "scripts/verify-mark-navigation-fixture.mjs"), str(binder)],
                       cwd=APP, check=True, capture_output=True, text=True)
        with hidden_electron(APP, binder, output / "profile") as renderer:
            check(renderer)
    print("PASS hidden spread pan: scripted and wheel panning keep the vertical place, page jumps still land on the page top")
