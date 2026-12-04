"""Real hidden UI: choose PNG, place, conflict, v2 library, save and reopen."""

from pathlib import Path
import base64
import json
import subprocess
import sys
from PIL import Image, ImageDraw

from lib.hidden_cdp import hidden_electron


APP = Path(__file__).resolve().parents[1]
ENGINE = APP.parent / "engine"
BINDER, ARTWORK, LIBRARY = (Path(arg).resolve() for arg in sys.argv[1:4])
PROFILE = BINDER.parent / "userdata"
DEV_ENV = {
    "WPT_DEV_GRAPHIC_STAMP": str(ARTWORK),
    "WPT_DEV_STAMP_LIBRARY_OPEN": str(LIBRARY),
    "WPT_DEV_STAMP_LIBRARY_SAVE": str(LIBRARY),
    "WPT_DEV_GRAPHIC_VERIFY_DELAY_MS": "750",
}


def saved_session():
    result = subprocess.run(
        [str(ENGINE / ".venv" / "bin" / "python"), "-m", "workpaper_engine.cli"],
        input=json.dumps({"cmd": "open_binder", "path": str(BINDER)}), text=True,
        capture_output=True, cwd=ENGINE, timeout=30,
    )
    if result.returncode:
        raise AssertionError(result.stderr or result.stdout)
    return json.loads(result.stdout)["binder"]["session"]


def menu(page):
    page.get_by_role("button", name="Open stamp menu").click()
    return page.locator(".stamp-panel")


def choose_and_define(page, label, meaning):
    panel = menu(page)
    panel.get_by_role("button", name="Choose PNG…").click()
    panel.get_by_alt_text("Selected graphic stamp artwork").wait_for()
    panel.get_by_label("Graphic label").fill(label)
    panel.get_by_label("Graphic meaning").fill(meaning)
    return panel


def save(page):
    page.locator(".savemenu .sm-main").click()
    page.get_by_text("Saved editable.pdf", exact=False).wait_for(timeout=30000)


with hidden_electron(APP, BINDER, PROFILE, DEV_ENV) as page:
    page.get_by_role("button", name="Open stamp menu").wait_for(timeout=30000)
    page.locator(".marklayer").first.wait_for(timeout=30000)
    panel = choose_and_define(page, "QA", "Agrees to support")
    panel.get_by_role("button", name="Save graphic stamp").click()
    page.locator(".marklayer").first.click(position={"x": 180, "y": 220})
    first = page.locator(".mark.is-graphic")
    first.wait_for()
    image = first.locator("img")
    if not image.is_visible():
        raise AssertionError("Placed graphic is not visible on the page")
    box = first.bounding_box()
    if not box or abs(box["width"] / box["height"] - 2) > 0.03:
        raise AssertionError(f"Graphic aspect ratio drifted: {box}")
    if "Agrees to support" not in page.locator(".mi-fields").inner_text():
        raise AssertionError("Pinned meaning is absent from the mark inspector")

    panel = menu(page)
    panel.get_by_role("button", name="Export library…").click()
    page.get_by_text("Stamp library exported", exact=False).wait_for()
    exported = json.loads(LIBRARY.read_text())
    if exported.get("version") != 2 or len(exported.get("graphicStamps", [])) != 1:
        raise AssertionError("Graphic palette did not export as v2")
    page.get_by_role("button", name="Open stamp menu").click()

    # The same chooser path now holds different artwork; the first placement
    # and exported library must retain their earlier pixel identity.
    replacement = Image.new('RGBA', (80, 40), (0, 0, 0, 0))
    ImageDraw.Draw(replacement).polygon([(8, 34), (40, 3), (72, 34)], fill=(190, 30, 45, 235))
    replacement.save(ARTWORK)

    panel = choose_and_define(page, "QA", "Second meaning")
    save_graphic = panel.get_by_role("button", name="Save graphic stamp")
    if not save_graphic.is_disabled():
        raise AssertionError("Graphic conflict did not require a decision")
    panel.get_by_label("Use selected graphic for future placements").check()
    # A direct undo removes the existing definition; redo restores it. The
    # earlier conflict choice must not silently authorize the restored entry.
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Meta+z")
    page.keyboard.press("Meta+z")
    panel.get_by_text("Graphic label already exists").wait_for(state="hidden")
    page.keyboard.press("Meta+Shift+z")
    page.keyboard.press("Meta+Shift+z")
    panel.get_by_text("Graphic label already exists").wait_for()
    if not save_graphic.is_disabled():
        raise AssertionError("A stale graphic conflict choice survived palette undo/redo")
    panel.get_by_label("Use selected graphic for future placements").check()
    save_graphic.click()
    page.locator(".marklayer").first.click(position={"x": 270, "y": 260})
    if page.locator(".mark.is-graphic").count() != 2:
        raise AssertionError("Second graphic did not place")

    panel = menu(page)
    panel.get_by_role("button", name="Import library…").click()
    preview = page.get_by_label("Stamp library import preview")
    preview.wait_for()
    apply = preview.get_by_role("button", name="Import library")
    if not apply.is_disabled() or "QA graphic conflict" not in preview.inner_text():
        raise AssertionError("Library graphic conflict was not previewed")
    preview.get_by_label("Use library graphic for future placements").check()
    # Undo and redo leave the same visible marks but advance the binder session.
    # The saved preview must not apply against that newer session.
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Meta+z")
    page.locator(".mark.is-graphic").nth(1).wait_for(state="hidden")
    page.keyboard.press("Meta+Shift+z")
    page.locator(".mark.is-graphic").nth(1).wait_for()
    apply.click()
    page.get_by_role("alert").filter(has_text="Binder changed since the import preview").wait_for()
    preview.get_by_role("button", name="Cancel import").click()
    page.get_by_role("button", name="Open stamp menu").click()

    panel = menu(page)
    panel.get_by_role("button", name="Import library…").click()
    preview = page.get_by_label("Stamp library import preview")
    preview.get_by_label("Use library graphic for future placements").check()
    preview.get_by_role("button", name="Import library").click()
    preview.get_by_role("button", name="Cancel import").click()
    page.wait_for_timeout(950)
    if "Second meaning" not in panel.get_by_role("button", name="Place graphic stamp QA").inner_text():
        raise AssertionError("Cancel during verification still changed the palette")
    page.get_by_role("button", name="Open stamp menu").click()

    panel = menu(page)
    panel.get_by_role("button", name="Import library…").click()
    preview = page.get_by_label("Stamp library import preview")
    preview.get_by_label("Use library graphic for future placements").check()
    apply = preview.get_by_role("button", name="Import library")
    apply.click()
    page.get_by_text("Stamp library imported.", exact=False).wait_for(timeout=30000)
    preview.wait_for(state="hidden")
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Meta+z")
    page.wait_for_function("() => document.querySelector('.stamp-primary')?.title.includes('Second meaning')")
    page.keyboard.press("Meta+Shift+z")
    page.wait_for_function("() => document.querySelector('.stamp-primary')?.title.includes('previous graphic definition')")
    if not page.locator('.stamp-armed-previous').is_visible() or "Second meaning" not in page.locator('.stamp-armed-previous').inner_text():
        raise AssertionError("The armed prior meaning is not visible after palette replacement")
    panel = menu(page)
    current_row = panel.get_by_role("button", name="Place graphic stamp QA")
    if " on" in (current_row.locator('xpath=..').get_attribute('class') or ''):
        raise AssertionError("The new palette definition is falsely marked armed")
    if page.locator('.stamp-primary img').get_attribute('src') == current_row.locator('img').get_attribute('src'):
        raise AssertionError("The armed button shows the replacement artwork, not the pinned artwork")
    page.get_by_role("button", name="Open stamp menu").click()
    # The tool was armed with the second definition before import. Its next
    # placement must use that captured artwork and meaning, not the new palette.
    page.locator(".marklayer").first.click(position={"x": 350, "y": 300})
    if page.locator(".mark.is-graphic").count() != 3:
        raise AssertionError("Armed graphic did not place after palette replacement")
    save(page)

session = saved_session()
marks = [mark for mark in session["marks"] if mark["kind"] == "graphic"]
if len(marks) != 3 or [mark["meaning"] for mark in marks] != ["Agrees to support", "Second meaning", "Second meaning"]:
    raise AssertionError(f"Placed meanings changed during palette import: {marks}")
if session["graphicStamps"][0]["meaning"] != "Agrees to support":
    raise AssertionError("Library decision did not replace the palette meaning")
assets = session["graphicAssets"]
if len(assets) != 2 or marks[0]["assetId"] == marks[1]["assetId"] or marks[1]["assetId"] != marks[2]["assetId"]:
    raise AssertionError("Armed placement lost its captured artwork after palette import")
for asset in assets.values():
    png = base64.b64decode(asset["pngBase64"])
    if b"Original private file" in png or b"This metadata must be discarded" in png:
        raise AssertionError("Original PNG metadata crossed into the binder")

with hidden_electron(APP, BINDER, BINDER.parent / "reopened-userdata", DEV_ENV) as page:
    images = page.locator(".mark.is-graphic img")
    images.first.wait_for(timeout=30000)
    if images.count() != 3:
        raise AssertionError("Saved graphic marks did not reopen on the page")
    page.screenshot(path=str(BINDER.parent / "reopened.png"))

print("PASS hidden graphic pick/place, stale preview, pending Cancel, armed snapshot, v2 library and reopen")
