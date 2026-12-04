"""Exercise manual and printed stated totals with native desktop and touch input."""
from hashlib import sha256
import json
from pathlib import Path
from playwright.sync_api import expect
import shutil
import subprocess

from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]
ENGINE = APP.parent / "engine"
PYTHON = ENGINE / ".venv/bin/python"


def fixture(directory):
    source = directory / "figures.pdf"
    working = directory / "working.pdf"
    from reportlab.pdfgen.canvas import Canvas
    pdf = Canvas(str(source), pagesize=(612, 792), invariant=1)
    pdf.drawString(60, 650, "Tape cover")
    pdf.drawString(60, 580, "Supporting balance")
    pdf.drawRightString(460, 580, "1,000.00")
    pdf.showPage()
    for name, y in [("Prior year", 650), ("Current year", 480)]:
        pdf.drawString(64, y, name)
        pdf.drawRightString(460, y, "750.00")
    pdf.save()
    code = r"""
import path from 'node:path'
import { Client } from '@modelcontextprotocol/sdk/client/index.js'
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js'
import { isolatedAgentAccess } from './scripts/lib/isolated-agent-access.mjs'
const [src, dest] = process.argv.slice(1)
const access = isolatedAgentAccess(dest + '.profile', [path.dirname(src)])
const client = new Client({name:'stated-test-fixture',version:'1'})
try {
  await client.connect(new StdioClientTransport({command:process.execPath,
    args:[path.resolve('out/mcp-server.cjs')],env:{...process.env,...access.env,WPT_NO_LIVE:'1'}}))
  const call = async (name,args={}) => {
    const r = await client.callTool({name,arguments:args})
    if(r.isError) throw Error(JSON.stringify(r.content))
    return r.content[0].text
  }
  await call('binder_add_pdfs',{paths:[src]})
  const [pageId] = (await call('binder_status')).match(/pg_\d+/g)
  await call('binder_add_tape',{pageId,entries:[1000],nx:.45,ny:.5,title:'Current footing'})
  await call('binder_save',{path:dest})
} finally { await client.close() }
"""
    subprocess.run(["node", "--input-type=module", "-e", code, str(source), str(working)],
                   cwd=APP, check=True, capture_output=True, text=True)
    return source, working


def test_ui(page, *, touch, from_find=False):
    page.locator(".tape").first.wait_for(timeout=30000)
    cdp = page.context.new_cdp_session(page)
    if touch:
        page.set_viewport_size({"width": 820, "height": 1100})
        cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 1})
        cdp.send("Emulation.setEmulatedMedia", {"features": [{"name": "pointer", "value": "coarse"}]})

    def select(node, *, touch_target=True):
        expect(node).to_be_enabled(timeout=30000)
        node.scroll_into_view_if_needed()
        if touch:
            box = node.bounding_box()
            assert box and (not touch_target or box["height"] >= 44), box
            point = {"x": box["x"] + box["width"] / 2, "y": box["y"] + box["height"] / 2, "id": 1}
            cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
            cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        else:
            node.click()

    select(page.locator(".tape").first, touch_target=False)
    pad = page.locator(".keypad")
    if from_find:
        select(pad.get_by_title("Link this line to a printed figure"), touch_target=False)
        select(pad.locator(".kp-source-list button").filter(has_text="Supporting balance"))
        pad.get_by_title("Jump to printed figure").wait_for()
        select(pad.get_by_title("Close (the tape stays)"), touch_target=False)
        select(page.locator(".touch-find-trigger" if touch else ".binder-find-trigger"))
        panel = page.get_by_role("search", name="Find in binder")
        query = panel.get_by_role("searchbox")
        query.fill("750.00")
        current = panel.locator(".binder-find-result").filter(has_text="Current year")
        current.wait_for(timeout=30000)
        prior = panel.locator(".binder-find-result").filter(has_text="Prior year")
        assert prior.count() == 1
        select(prior)
        expect(prior).to_have_attribute("aria-current", "true", timeout=30000)
        panel.get_by_role("combobox", name="Destination tape").select_option(index=1)
        preview = panel.get_by_role("button", name="Compare tape to this figure…")
        select(preview)
        region = panel.get_by_role("region", name="Printed figure comparison")
        region.get_by_text("Prior year", exact=False).wait_for()
        select(region.get_by_role("button", name="Cancel comparison"))
        assert not region.count()
        select(current)
        expect(current).to_have_attribute("aria-current", "true", timeout=30000)
        select(preview)
        region.get_by_text("Current year", exact=False).wait_for()
        assert region.locator("dd").all_text_contents() == ["1000.00", "750.00", "+250.00"]
        assert "All tape lines have verified PDF sources" in region.inner_text()
        select(region.locator("summary"))
        assert "Supporting balance" in region.locator("li").inner_text()
        select(region.get_by_role("button", name="Save comparison"))
        recorded = panel.get_by_role("button", name="Open checked tape")
        recorded.wait_for()
        assert not region.count()
        select(recorded)
        pad.get_by_role("button", name="View stated source").wait_for()
    else:
        keypad_comparison(pad, select)

    saved = pad.get_by_role("button", name="View stated source")
    saved.wait_for()
    assert "+250.00" in pad.locator(".kp-footing-diff").inner_text()
    select(saved)
    mark = page.locator(".source-highlight")
    mark.wait_for()
    assert page.locator(".pagenum").input_value() == "2"
    top = mark.evaluate("el => parseFloat(el.style.top)")
    assert 35 < top < 43, top
    select(pad.get_by_role("button", name="Back to tape"))
    page.wait_for_function("document.querySelector('.pagenum')?.value === '1'")
    if from_find:
        select(pad.get_by_title("Close (the tape stays)"), touch_target=False)
        if touch: select(page.get_by_role("button", name="Tools", exact=True))
        select(page.get_by_role("button", name="Status", exact=True))
        select(page.locator(".st-label").filter(has_text="Reviewed"), touch_target=False)
    page.keyboard.press("ControlOrMeta+s")
    page.wait_for_function("""() => {
      const status = document.querySelector('.statusbar')?.textContent || '';
      return status.includes('saved') && !status.includes('unsaved changes');
    }""", timeout=30000)
    cdp.detach()


def keypad_comparison(pad, select):
    choose = pad.get_by_role("button", name="Choose stated figure…")

    def choose_current():
        select(choose)
        picker = pad.get_by_role("region", name="Choose printed figure")
        picker.get_by_role("combobox").select_option(index=1)
        picker.get_by_role("button", name="750.00", exact=False).first.wait_for()
        options = picker.locator(".kp-source-list button")
        assert options.count() == 2, options.all_inner_texts()
        select(options.filter(has_text="Current year"))
        assert pad.locator("#kp-stated-total").input_value() == "750.00"
        assert "Current year" in pad.locator(".kp-stated-origin").inner_text()

    choose_current()
    pad.locator("#kp-stated-total").fill("751")
    assert not pad.get_by_role("status").filter(has_text="Current year").count()
    choose_current()
    select(pad.get_by_role("button", name="Foot tape", exact=True))


if __name__ == "__main__":
    with hidden_test_directory("ledgerpdf-stated-") as tmp:
        root = Path(tmp)
        source, seed = fixture(root)
        original = sha256(source.read_bytes()).digest()
        for touch, from_find in [(False, True), (True, True), (False, False), (True, False)]:
            working = root / (("touch" if touch else "desktop") + ("-find.pdf" if from_find else ".pdf"))
            shutil.copyfile(seed, working)
            with hidden_electron(APP, working, root / (working.stem + "-profile")) as page:
                test_ui(page, touch=touch, from_find=from_find)
            opened = subprocess.run([str(PYTHON), "-m", "workpaper_engine.cli"], cwd=ENGINE,
                input=json.dumps({"cmd": "open_binder", "path": str(working)}),
                text=True, capture_output=True, check=True)
            binder = json.loads(opened.stdout)["binder"]
            assert binder["payload_intact"]
            session = binder["session"]
            footing = session["tapes"][0]["footing"]
            assert footing["expectedCents"] == 75000 and "Current year" in footing["statedSource"]["context"]
            assert len(session["footingExceptions"]) == 1 and "250.00" in session["footingExceptions"][0]["detail"]
            if from_find:
                assert len(session["tapes"][0]["entries"]) == 1
                assert "Supporting balance" in session["tapes"][0]["entries"][0]["source"]["context"]
                assert session["statuses"][session["pages"][0]["id"]]["status"] == "reviewed"
        assert sha256(source.read_bytes()).digest() == original
    print("Desktop and touch verified Find and keypad comparisons, exact duplicate selection, jump and Back, and the open $250 finding after page review.")
