"""Opt-in hidden Electron verification of the real Comments panel.

Run from the checkout root under spike/check_background_verification.py with
PYTHONPATH pointing at the main checkout's app/scripts (for lib.hidden_cdp).
Needs the engine venv (the fixture builds synthetic PDFs with it).
"""
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from lib.hidden_cdp import hidden_electron


APP = Path(__file__).resolve().parents[1]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def open_panel(page):
    toggle = page.locator(".comments-toggle")
    if not toggle.is_visible():
        page.get_by_role("button", name="Outline", exact=True).click()
    if toggle.get_attribute("aria-expanded") != "true":
        toggle.click()
    assert toggle.get_attribute("aria-expanded") == "true"
    return page.locator(".comments-panel")


def indicator_state(page, comment_id):
    """Where the visible indicator is, relative to its page and to the scroll viewport."""
    return page.evaluate("""id => {
      const mark = document.querySelector(`.source-comment-highlight[data-comment-id="${id}"]`);
      const ring = document.querySelector('.source-comment-ring');
      const scroller = document.querySelector('.sheet-scroll');
      if (!mark || !ring || !scroller) return null;
      const parent = mark.offsetParent.getBoundingClientRect();
      const box = mark.getBoundingClientRect();
      const view = scroller.getBoundingClientRect();
      const cx = (box.left + box.right) / 2;
      const cy = (box.top + box.bottom) / 2;
      const ringBox = ring.getBoundingClientRect();
      return {
        nx: (cx - parent.left) / parent.width, ny: (cy - parent.top) / parent.height,
        width: parent.width, height: parent.height,
        visible: cx >= view.left + 3 && cx <= view.right - 3 && cy >= view.top + 3 && cy <= view.bottom - 3,
        ringVisible: ringBox.width >= 20 && ringBox.height >= 20,
        label: mark.getAttribute('aria-label'),
        count: document.querySelectorAll('.source-comment-highlight').length
      };
    }""", comment_id)


def expect_indicator(page, row, page_number, rect=None):
    page.wait_for_function("""([id, pageNumber]) => {
      const mark = document.querySelector(`.source-comment-highlight[data-comment-id="${id}"]`);
      const scroller = document.querySelector('.sheet-scroll');
      if (!mark || !scroller) return false;
      const box = mark.getBoundingClientRect();
      const view = scroller.getBoundingClientRect();
      const cx = (box.left + box.right) / 2, cy = (box.top + box.bottom) / 2;
      return (pageNumber === null || document.querySelector('.pagenum')?.value === String(pageNumber)) &&
        cx >= view.left + 3 && cx <= view.right - 3 && cy >= view.top + 3 && cy <= view.bottom - 3;
    }""", arg=[row["id"], page_number], timeout=8000)
    state = indicator_state(page, row["id"])
    assert state and state["visible"] and state["ringVisible"], state
    assert state["count"] == 1, "exactly one indicator is shown"
    rect = rect or row["rect"]
    expected_x = (rect[0] + rect[2]) / 2
    expected_y = (rect[1] + rect[3]) / 2
    # Tolerance covers the fixed minimum size of the box at very low zoom.
    assert abs(state["nx"] - expected_x) <= 0.004 + 4 / state["width"], (state, rect)
    assert abs(state["ny"] - expected_y) <= 0.004 + 4 / state["height"], (state, rect)
    return state


def turned_rect(rect):
    """A 90 degree clockwise binder turn maps displayed (x, y) to (1 - y, x)."""
    return [1 - rect[3], rect[0], 1 - rect[1], rect[2]]


def adopt_live_rows(page, expected):
    """Bind expected rows (independent metadata) to the live session's comment ids.

    Comment ids derive from the source digest, which differs between the raw imported
    sources and the active snapshots of this session, so fixture ids are never used.
    Page instance, kind, author and contents are matched first, then the landing
    rectangle; only then is the live id adopted."""
    buttons = page.locator(".comments-row")
    assert buttons.count() == len(expected), (buttons.count(), len(expected))
    adopted = []
    for at, row in enumerate(expected):
        button = buttons.nth(at)
        assert button.get_attribute("data-page-id") == row["pageId"], ("page instance", at)
        assert button.get_attribute("data-comment-kind") == row["kind"], ("kind", at)
        label = button.get_attribute("aria-label") or ""
        assert label.startswith(f'Page {row["binderPage"]}'), (label, row["binderPage"])
        assert f'source page {row["binderPage"]},' in label, (label, row["binderPage"])
        if row["author"]:
            assert f' by {row["author"]}' in label, (label, row["author"])
        if row["contents"]:
            expected_contents = row["contents"].replace(chr(0x202e), "[U+202E]")
            assert label.endswith(f': {expected_contents}'), (label, expected_contents)
        adopted.append({**row, "id": button.get_attribute("data-comment-id")})
    assert len({row["id"] for row in adopted}) == len(expected)
    for row in adopted:
        row_button(page, row).click()
        expect_indicator(page, row, row["binderPage"])
    return adopted


def no_indicator(page):
    return page.evaluate("() => document.querySelectorAll('.source-comment-highlight, .source-comment-ring, .source-comment-quad').length") == 0


def row_button(page, row):
    return page.locator(f'.comments-row[data-comment-id="{row["id"]}"]')


def set_zoom(page, target):
    want = int(target.rstrip("%"))
    for _ in range(40):
        have = int(page.locator(".zoom-pct").inner_text().rstrip("%"))
        if have == want:
            return
        word = "in" if have < want else "out"
        page.locator(f'.zoom button[title^="Zoom {word}"]').click()
        page.wait_for_timeout(60)
    assert page.locator(".zoom-pct").inner_text() == target, "zoom control did not reach the target"


def check(page, fixture):
    page.wait_for_function("""() => {
      const text = document.querySelector('.statusbar .muted')?.textContent || '';
      return text.includes('synthetic-comments.pdf') && text.includes(' · saved');
    }""", timeout=30000)
    status = page.locator(".statusbar .muted").inner_text()
    assert "saved" in status and "unsaved changes" not in status, status
    expected_rows = fixture["rows"]
    pages = fixture["pages"]

    # ---- discoverable, accessible entry in the sidebar, no source marks at all
    panel = open_panel(page)
    toggle = page.locator(".comments-toggle")
    assert toggle.bounding_box()["height"] >= 20
    buttons = panel.locator(".comments-row")
    page.wait_for_function("() => document.querySelectorAll('.comments-row').length > 0", timeout=20000)
    assert buttons.count() == len(expected_rows) == 8, buttons.count()
    set_zoom(page, "100%")
    # Ids come from this live session, after page, metadata and rectangle match the public listing.
    rows = adopt_live_rows(page, expected_rows)
    listed = [row["id"] for row in rows]
    page.keyboard.press("Escape")
    assert len(set(listed)) == 8
    # Equal contents and authors on the same and on different pages remain separate rows.
    equal = [row for row in rows if row["contents"] == "Review this amount" and row["author"] == "Pat"]
    assert len(equal) == 3 and len({row["pageId"] for row in equal}) == 2
    for at in range(buttons.count()):
        box = buttons.nth(at).bounding_box()
        assert box and box["height"] >= 44, box
        assert (buttons.nth(at).get_attribute("aria-label") or "").startswith("Page "), "rows are labeled"
    assert "Hidden comment" not in panel.inner_text() and "example.invalid" not in panel.inner_text()
    assert page.locator(".comments-row", has_text="Résumé").count() == 1

    # ---- every row lands on its own mark, at high and at low zoom
    for zoom in ("800%", "100%", "25%"):
        set_zoom(page, zoom)
        for row in rows:
            row_button(page, row).click()
            # At 25% every page fits on screen, so the page counter is not asserted there.
            expect_indicator(page, row, None if zoom == "25%" else row["binderPage"])
            assert page.locator(f'.comments-row[data-comment-id="{row["id"]}"]').get_attribute("aria-current") == "true"
            if row["kind"] == "Highlight":
                assert page.locator(".source-comment-quad").count() >= 1, "highlight quads are drawn"
    # The inspector, marks and dirty state are untouched by reading comments.
    assert page.locator("[data-inspector-id]").count() == 0, "comments opened the mark inspector"
    assert page.locator(".statusbar .muted").inner_text() == status, "reading comments changed the binder state"
    assert page.locator(".marklayer.is-armed").count() == 0

    # ---- Escape ends the indicator and does not move anything else
    row_button(page, rows[0]).focus()
    page.keyboard.press("Escape")
    page.wait_for_function("() => document.querySelectorAll('.source-comment-highlight').length === 0")

    # ---- a late source check never displaces a newer page change
    set_zoom(page, "100%")
    page.locator(f'.thumb[data-page-id="{pages[2]}"]').click()
    page.wait_for_function("() => document.querySelector('.pagenum')?.value === '3'")
    tall = next(row for row in rows if row["contents"] == "tall")
    page.evaluate("""([rowId, pageId]) => {
      document.querySelector(`.comments-row[data-comment-id="${rowId}"]`).click();
      document.querySelector(`.thumb[data-page-id="${pageId}"]`).click();
    }""", [tall["id"], pages[0]])
    page.wait_for_timeout(1500)
    assert page.locator(".pagenum").input_value() == "1", "a late comment result displaced manual navigation"
    assert no_indicator(page), "a stale comment result drew an indicator"

    # ---- reorder: the indicator clears, the list reloads in the new binder order, ids persist
    row_button(page, rows[0]).click()
    expect_indicator(page, rows[0], rows[0]["binderPage"])
    page.locator(f'.thumb[data-page-id="{pages[5]}"]').click()
    page.locator(".page-move-trigger").click()
    dialog = page.locator("dialog.page-move-dialog")
    dialog.locator('input[type="number"]').fill("1")
    dialog.get_by_role("button", name="Move pages").click()
    page.wait_for_function("""pageId => document.querySelector('.comments-row')?.dataset.pageId === pageId""",
                           arg=pages[5], timeout=10000)
    assert no_indicator(page), "reordering left an indicator on a moved page"
    moved = [page.locator(".comments-row").nth(at).get_attribute("data-comment-id")
             for at in range(page.locator(".comments-row").count())]
    assert moved[0] == rows[-1]["id"] and sorted(moved) == sorted(listed), "reorder changed comment identities"
    turned = rows[-1]
    row_button(page, turned).click()
    expect_indicator(page, turned, 1)
    first = rows[0]
    row_button(page, first).click()
    expect_indicator(page, first, 2)

    # ---- binder rotation: indicator clears and lands on the rotated display
    cropped = next(row for row in rows if row["pageId"] == pages[3])
    page.locator(f'.thumb[data-page-id="{pages[3]}"]').click()
    page.locator('button[title^="Rotate right"]').first.click()
    page.wait_for_timeout(500)
    assert no_indicator(page), "rotation left an old indicator"
    page.wait_for_function("() => document.querySelectorAll('.comments-row').length === 8", timeout=10000)
    row_button(page, cropped).click()
    expect_indicator(page, cropped, 5, turned_rect(cropped["rect"]))


if __name__ == "__main__":
    subprocess.run(["npm", "run", "build:mcp"], cwd=APP, check=True, capture_output=True)
    with TemporaryDirectory(prefix="ledgerpdf-comments-") as directory:
        output = Path(directory)
        binder = output / "synthetic-comments.pdf"
        fixture = json.loads(subprocess.run(["node", str(APP / "scripts/verify-binder-comments-fixture.mjs"),
                                             str(binder)], cwd=APP, check=True, capture_output=True,
                                            text=True).stdout)
        sources = [fixture["comments"], fixture["geometry"]]
        original = [digest(binder), *map(digest, sources)]
        with hidden_electron(APP, binder, output / "profile") as renderer:
            check(renderer, fixture)
        assert [digest(binder), *map(digest, sources)] == original, "the binder or a source file changed on disk"
    print("PASS hidden binder comments: panel rows, distinct equal notes, exact landing at 800%/100%/25%, "
          "stale result ignored, reorder and rotation, read-only sources and binder")
