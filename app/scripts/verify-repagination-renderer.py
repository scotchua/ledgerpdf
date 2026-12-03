"""Drive the actual hidden renderer and inspect each saved PDF state."""

from pathlib import Path
import json
import re
import subprocess
import sys

from lib.hidden_cdp import hidden_electron


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / "engine"
PY = ENGINE / ".venv" / "bin" / "python"
BINDER = Path(sys.argv[1]).resolve()


def engine(command):
    result = subprocess.run(
        [str(PY), "-m", "workpaper_engine.cli"], input=json.dumps(command),
        text=True, capture_output=True, cwd=ENGINE, timeout=30,
    )
    if result.returncode:
        raise AssertionError(f"Engine {command['cmd']}: {result.stdout} {result.stderr}")
    return json.loads(result.stdout)


def saved_state():
    binder = engine({"cmd": "open_binder", "path": str(BINDER)})["binder"]
    session = binder["session"]
    probe = engine({"cmd": "probe", "path": str(BINDER)})["probe"]
    return session, probe


def artifacts(session):
    return {key: session.get(key) for key in
            ("marks", "links", "bookmarks", "bookmarkPages", "titles")}


def printed_state(probe):
    pages = probe["pages"]
    annotations = [page.get("annotations", []) for page in pages]
    tick = [i for i, row in enumerate(annotations) if any(a.get("wpt_kind") == "tick" for a in row)]
    links = [(i, a.get("dest_page")) for i, row in enumerate(annotations)
             for a in row if a.get("wpt_kind") == "link"]
    outline = [(node["title"], node.get("dest_page")) for node in probe["outline"]]
    return tick, sorted(links), outline


def assert_printed(probe, reordered):
    tick, links, outline = printed_state(probe)
    expected_tick = [3] if reordered else [0]
    # A p.2 and B p.3 exchange destinations at different physical offsets.
    expected_links = [(2, 4), (4, 2)] if reordered else [(1, 5), (5, 1)]
    if tick != expected_tick or links != expected_links:
        raise AssertionError(f"Mark/link targets drifted: {tick}, {links}")
    starts = {name.split(" (")[0]: dest for name, dest in outline}
    a, b = starts.get("fixture_a"), starts.get("fixture_b")
    if (a, b) != ((3, 0) if reordered else (0, 3)):
        raise AssertionError(f"Bookmark targets drifted: {outline}")


def save_and_read(page):
    page.locator(".savemenu .sm-main").click()
    page.locator(".statusbar > span").first.filter(has_text=re.compile(r"^Saved ")).wait_for(timeout=30000)
    return saved_state()


initial, initial_probe = saved_state()
original = [p["id"] for p in initial["pages"]]
if len(original) != 6:
    raise AssertionError(f"Expected six pages, got {len(original)}")
assert_printed(initial_probe, False)
target = original[3:] + original[:3]

with hidden_electron(APP, BINDER, BINDER.parent / "userdata") as page:
    page.get_by_role("button", name="Repaginate from bookmarks…").wait_for(timeout=30000)
    page.get_by_role("button", name="Repaginate from bookmarks…").click()
    group = page.get_by_role("group", name="Bookmark sections")
    group.locator("label").filter(has_text="fixture_a").first.locator("input").check()
    group.locator("label").filter(has_text="fixture_b").first.locator("input").check()
    page.get_by_role("button", name="Move section 2 up").click()
    page.get_by_label("Template name").fill("B then A")
    page.get_by_role("button", name="Save template").click()
    page.get_by_role("button", name="Preview page order").click()
    preview = page.get_by_label("Repagination preview")
    preview.wait_for()
    preview_text = preview.inner_text()
    if "source p.1" not in preview_text or "fixture_b" not in preview_text or "fixture_a" not in preview_text:
        raise AssertionError(f"Preview lacks source page or section names: {preview_text}")
    if "go to the end" not in page.locator(".bm-repagination-body").inner_text():
        raise AssertionError("Unfiled page behavior is not explained")
    preview.get_by_role("button", name="Apply page order").click()
    page.get_by_text("Page order applied. Undo is available.").wait_for()

    applied, applied_probe = save_and_read(page)
    if [p["id"] for p in applied["pages"]] != target:
        raise AssertionError("Renderer Apply did not reorder all pages")
    if artifacts(applied) != artifacts(initial):
        raise AssertionError("Renderer Apply changed mark/bookmark/link identities")
    assert_printed(applied_probe, True)

    page.locator('button[title^="Undo"]').click()
    page.locator(".statusbar > span").first.get_by_text("Undo.").wait_for()
    undone, undone_probe = save_and_read(page)
    if [p["id"] for p in undone["pages"]] != original or artifacts(undone) != artifacts(initial):
        raise AssertionError("One Undo did not restore page order and targets")
    assert_printed(undone_probe, False)

    page.locator('button[title^="Undo"]').click()
    page.get_by_text("Nothing to undo.").wait_for()
    page.locator('button[title^="Redo"]').click()
    page.locator(".statusbar > span").first.get_by_text("Redo.").wait_for()
    redone, redone_probe = save_and_read(page)
    if [p["id"] for p in redone["pages"]] != target or artifacts(redone) != artifacts(initial):
        raise AssertionError("One Redo did not restore new order and targets")
    assert_printed(redone_probe, True)

print("PASS renderer applied one undo entry; undo/redo preserved marks, bookmarks and link targets")
