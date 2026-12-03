"""Exercise manual and printed stated totals with native desktop and touch input."""
from hashlib import sha256
import json
from pathlib import Path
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


def test_ui(page, *, touch):
    page.locator(".tape").first.wait_for(timeout=30000)
    cdp = page.context.new_cdp_session(page)
    if touch:
        page.set_viewport_size({"width": 820, "height": 1100})
        cdp.send("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 1})
        cdp.send("Emulation.setEmulatedMedia", {"features": [{"name": "pointer", "value": "coarse"}]})

    def select(node, *, touch_target=True):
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
    page.keyboard.press("ControlOrMeta+s")
    page.wait_for_function("""() => {
      const status = document.querySelector('.statusbar')?.textContent || '';
      return status.includes('saved') && !status.includes('unsaved changes');
    }""", timeout=30000)
    cdp.detach()


if __name__ == "__main__":
    with hidden_test_directory("ledgerpdf-stated-") as tmp:
        root = Path(tmp)
        source, seed = fixture(root)
        original = sha256(source.read_bytes()).digest()
        for touch in (False, True):
            working = root / ("touch.pdf" if touch else "desktop.pdf")
            shutil.copyfile(seed, working)
            with hidden_electron(APP, working, root / (working.stem + "-profile")) as page:
                test_ui(page, touch=touch)
            opened = subprocess.run([str(PYTHON), "-m", "workpaper_engine.cli"], cwd=ENGINE,
                input=json.dumps({"cmd": "open_binder", "path": str(working)}),
                text=True, capture_output=True, check=True)
            binder = json.loads(opened.stdout)["binder"]
            assert binder["payload_intact"]
            session = binder["session"]
            footing = session["tapes"][0]["footing"]
            assert footing["expectedCents"] == 75000 and "Current year" in footing["statedSource"]["context"]
            assert len(session["footingExceptions"]) == 1 and "250.00" in session["footingExceptions"][0]["detail"]
        assert sha256(source.read_bytes()).digest() == original
    print("Desktop and touch chose the current-year occurrence, detached a manual override, verified the exact jump and Back, and saved the open $250 finding.")
