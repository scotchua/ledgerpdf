/**
 * Real desktop app structured send-out regression (headings and tables).
 *
 * Opens a synthetic, untagged, embedded-font two-page PDF in hidden Electron
 * (`WPT_DEV_SHOW_WINDOW=0`, isolated user data, scripted save path, no native
 * panel), opens Send-Out Preflight (`ControlOrMeta+e`) and drives the real fields:
 * tagged export opt-in, document title, H1 North (page 1), H2 South (page 2) and
 * one tab-separated table per page with a printed "Comparison" caption.
 *
 * The run first enters an out-of-range page and checks that the send is blocked
 * and nothing is written, corrects it, and sends. Then, in plain Python with
 * pikepdf (installed in the engine venv), it reads the saved copy back: structure
 * roles, column scopes, caption, heading levels, title and the marked-content text
 * of every cell, per page. The source bytes must be unchanged and the copy a
 * separate file.
 *
 * A second run makes a valid table page invalid and immediately submits,
 * then changes a valid heading to another printed heading and checks the
 * actual exported H2. Both sends run at the first rendered change.
 *
 * This is a structural readback only. It does not run veraPDF and claims no
 * PDF/UA compliance; `verify-desktop-accessible-export` and the other existing
 * gates stay the independent checks for that.
 *
 * Also verifies a held Enter cannot confirm Send anyway. To run only the
 * scripted-cancel case after building, pass --repeat-only to this script.
 * Run (from app/): npm run verify:structured-send-out
 */
const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const { createHash } = require('node:crypto')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { setTimeout: delay } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const electron = require('electron')

const TITLE = 'Quarterly trial balances'
const HEADERS = ['Account', 'Current', 'Prior']
const NORTH_ROWS = [['Opening', '($250.00)', '$250.00'], ['Correction', '-$175.50', '$175.50']]
const SOUTH_ROWS = [['Opening', '$250.00', '($250.00)'], ['Correction', '$175.50', '-$175.50']]
const tsv = (rows) => [HEADERS, ...rows].map((row) => row.join('\t')).join('\n')

const FIXTURE_PY = String.raw`
import sys
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

out, font = sys.argv[1:3]
pdfmetrics.registerFont(TTFont("StructuredFixture", font))
c = Canvas(out, pagesize=(612, 792), initialFontName="StructuredFixture", pageCompression=0)
pages = (
    ("North", (("Opening", "($250.00)", "$250.00"), ("Correction", "-$175.50", "$175.50"))),
    ("South", (("Opening", "$250.00", "($250.00)"), ("Correction", "$175.50", "-$175.50"))),
)
xs = (72, 240, 390)
for name, rows in pages:
    c.setFont("StructuredFixture", 14)
    c.drawString(72, 740, name)
    if name == "South":
        c.drawString(72, 770, "Revised South Heading")
    c.setFont("StructuredFixture", 11)
    c.drawString(72, 700, "Comparison")
    for x, text in zip(xs, ("Account", "Current", "Prior")):
        c.drawString(x, 676, text)
    for y, cells in zip((656, 636), rows):
        for x, text in zip(xs, cells):
            c.drawString(x, y, text)
    c.drawString(72, 600, "Synthetic data for regression use only.")
    c.showPage()
c.save()
`

// Reads the saved copy the way a reader would: marked-content text is decoded with
// the font's own Unicode mapping and attached to the structure element that owns it.
const READBACK_PY = String.raw`
import json, sys
sys.path.insert(0, sys.argv[2])
import pikepdf
from pikepdf import Array, Dictionary, Name
from workpaper_engine.accessible_export import _decode_pdf_string, _extract_tounicode_map, _simple_encoding_table

def items(value):
    return list(value) if isinstance(value, Array) else ([] if value is None else [value])

texts = {}
page_no = {}
untagged = 0
with pikepdf.open(sys.argv[1]) as pdf:
    root = pdf.Root.get("/StructTreeRoot")
    for index, page in enumerate(pdf.pages):
        page_gen = page.obj.objgen
        page_no[page_gen] = index + 1
        resources = page.obj.get("/Resources")
        fonts = resources.get("/Font") if isinstance(resources, Dictionary) else None
        stack, cache, font_name = [], {}, ""
        for inst in pikepdf.parse_content_stream(page):
            if not hasattr(inst, "operator"):
                continue
            operands, operator = inst
            op = str(operator)
            if op == "BDC":
                prop = operands[1] if len(operands) > 1 else None
                mcid = int(prop["/MCID"]) if isinstance(prop, Dictionary) and "/MCID" in prop else None
                if mcid is not None:
                    texts.setdefault((page_gen, mcid), [])
                stack.append(mcid)
            elif op == "BMC":
                stack.append(None)
            elif op == "EMC":
                if stack:
                    stack.pop()
            elif op == "Tf" and operands:
                font_name = str(operands[0])
            elif op in ("Tj", "TJ", "'", '"'):
                current = next((m for m in reversed(stack) if m is not None), None)
                if current is None:
                    untagged += 1
                    continue
                strings = ([el for el in operands[0] if isinstance(el, pikepdf.String)]
                           if op == "TJ" and operands and isinstance(operands[0], Array)
                           else [operands[-1]] if operands and isinstance(operands[-1], pikepdf.String) else [])
                fobj = fonts.get(font_name) if isinstance(fonts, Dictionary) else None
                if font_name not in cache:
                    cache[font_name] = (_extract_tounicode_map(fobj), _simple_encoding_table(fobj))
                (cmap, code_len), simple = cache[font_name]
                for el in strings:
                    decoded, _ = _decode_pdf_string(bytes(el), fobj, cmap, code_len, simple)
                    texts[(page_gen, current)].append(decoded)

    def walk(node, page_gen):
        pg = node.get("/Pg")
        if isinstance(pg, Dictionary):
            page_gen = pg.objgen
        out = {"role": str(node.get("/S")), "page": page_no.get(page_gen), "kids": []}
        attrs = node.get("/A")
        if isinstance(attrs, Dictionary):
            out["scope"] = str(attrs.get("/Scope")) if "/Scope" in attrs else None
        text = ""
        for kid in items(node.get("/K")):
            if isinstance(kid, int):
                text += "".join(texts.get((page_gen, int(kid)), []))
            elif isinstance(kid, Dictionary):
                kind = kid.get("/Type")
                if kind == Name("/MCR"):
                    kid_pg = kid.get("/Pg")
                    key = (kid_pg.objgen if isinstance(kid_pg, Dictionary) else page_gen, int(kid.get("/MCID")))
                    text += "".join(texts.get(key, []))
                elif kind != Name("/OBJR"):
                    out["kids"].append(walk(kid, page_gen))
        out["text"] = text.strip()
        return out

    tree = [walk(top, None) for top in items(root.get("/K")) if isinstance(top, Dictionary)] if isinstance(root, Dictionary) else None
    print(json.dumps({
        "tree": tree,
        "pages": len(pdf.pages),
        "untaggedText": untagged,
        "title": str(pdf.docinfo.get("/Title", "")),
        "hasStructTree": isinstance(root, Dictionary),
    }))
`

function python(pyBin, code, args) {
  const proc = spawnSync(pyBin, ['-I', '-c', code, ...args], { encoding: 'utf-8' })
  if (proc.error) throw proc.error
  assert.equal(proc.status, 0, proc.stderr || proc.stdout)
  return proc.stdout
}

const sha256 = (file) => createHash('sha256').update(fs.readFileSync(file)).digest('hex')

function collect(nodes, test, found = []) {
  for (const node of nodes) {
    if (test(node.role)) found.push(node)
    collect(node.kids, test, found)
  }
  return found
}

function verifySavedCopy(pyBin, engineDir, pdf, southHeading) {
  const back = JSON.parse(python(pyBin, READBACK_PY, [pdf, engineDir]))
  assert.equal(back.pages, 2, 'the copy keeps both pages')
  assert.equal(back.hasStructTree, true, 'the copy has a structure tree')
  assert.equal(back.untaggedText, 0, 'text painted outside any marked-content sequence')
  assert.equal(back.title, TITLE, 'document title')

  const headings = collect(back.tree, (role) => /^\/H[1-6]?$/.test(role))
  assert.deepEqual(
    headings.map((node) => [node.role, node.page, node.text]),
    [['/H1', 1, 'North'], ['/H2', 2, southHeading]],
    'headings, levels and pages'
  )

  const tables = collect(back.tree, (role) => role === '/Table')
  assert.deepEqual(tables.map((node) => node.page), [1, 2], 'one table on each page')
  const expectRows = [NORTH_ROWS, SOUTH_ROWS]
  tables.forEach((table, at) => {
    const label = `page ${at + 1} table`
    const captions = table.kids.filter((kid) => kid.role === '/Caption')
    assert.deepEqual(captions.map((kid) => kid.text), ['Comparison'], `${label} caption`)
    const rows = table.kids.filter((kid) => kid.role === '/TR')
    assert.equal(rows.length, 3, `${label} rows`)
    const [head, ...body] = rows
    assert.deepEqual(head.kids.map((cell) => cell.role), ['/TH', '/TH', '/TH'], `${label} header roles`)
    assert.deepEqual(head.kids.map((cell) => cell.text), HEADERS, `${label} header labels`)
    head.kids.forEach((cell) => assert.equal(cell.scope, '/Column', `${label} header scope`))
    assert.deepEqual(body.map((row) => row.kids.map((cell) => cell.role)),
      [['/TD', '/TD', '/TD'], ['/TD', '/TD', '/TD']], `${label} data roles`)
    assert.deepEqual(body.map((row) => row.kids.map((cell) => cell.text)), expectRows[at], `${label} data values`)
  })
  const allTd = tables.flatMap((table) => table.kids.filter((kid) => kid.role === '/TR').slice(1).flatMap((row) => row.kids))
  assert.deepEqual(allTd.map((cell) => cell.text), [...NORTH_ROWS, ...SOUTH_ROWS].flat(), 'twelve ordered TD values')
  const allTh = tables.flatMap((table) => table.kids.filter((kid) => kid.role === '/TR')[0].kids)
  assert.equal(allTh.length, 6, 'six column headers')
}

let chooserCalls = 0
if (!process.versions.electron) {
  const { buildPython } = require('./lib/build-python.mjs')
  const appDir = path.resolve(__dirname, '..')
  const repoDir = path.resolve(appDir, '..')
  const engineDir = path.join(repoDir, 'engine')
  const pyBin = buildPython()
  const fontPath = path.join(repoDir, 'tools', 'document-intelligence', 'assets', 'fonts', 'LiberationSans-Regular.ttf')
  const rendererUrl = pathToFileURL(path.join(appDir, 'out/renderer/index.html')).href
  const work = fs.mkdtempSync(path.join(os.tmpdir(), 'lpdf-structured-send-out-'))

  try {
    const srcPdf = path.join(work, 'source-untagged.pdf')
    python(pyBin, FIXTURE_PY, [srcPdf, fontPath])
    const before = JSON.parse(python(pyBin, READBACK_PY, [srcPdf, engineDir]))
    assert.equal(before.pages, 2)
    assert.equal(before.hasStructTree, false, 'the fixture must start untagged')
    const sourceHash = sha256(srcPdf)

    function launch(mode) {
      const repeat = mode === 'repeat-only'
      const outPdf = path.join(work, mode + '.pdf')
      const result = spawnSync(electron, [__filename, '--' + mode], {
        cwd: appDir,
        stdio: 'inherit',
        timeout: 180000,
        killSignal: 'SIGKILL',
        env: {
          ...process.env,
          WPT_DEV_SHOW_WINDOW: '0',
          WPT_DEV_OPEN: srcPdf,
          WPT_DEV_USERDATA: path.join(work, mode),
          ELECTRON_RENDERER_URL: rendererUrl,
          ...(repeat
            ? { WPT_DEV_MARKS: '1', WPT_DEV_PREFLIGHT: '1', WPT_DEV_BINDER_SAVE_SEQUENCE: '[null]' }
            : { WPT_DEV_BOOKMARK_INDEX_SAVE: outPdf })
        }
      })
      if (result.error) throw result.error
      assert.equal(result.status, 0, 'verify-structured-send-out Electron run failed')
      assert.equal(sha256(srcPdf), sourceHash, 'the source PDF must be unchanged')
      assert.equal(fs.existsSync(outPdf), !repeat, mode + ' output')
      if (!repeat) {
        assert.notEqual(path.resolve(outPdf), path.resolve(srcPdf), 'the copy must be a separate file')
        verifySavedCopy(pyBin, engineDir, outPdf, mode === 'transitions' ? 'Revised South Heading' : 'South')
      }
    }
    launch('repeat-only')
    if (process.argv.includes('--repeat-only')) return
    launch('corrected')
    launch('transitions')
    console.log('PASS valid to valid: exported page 2 H2 is Revised South Heading')
    console.log('verify-structured-send-out: PASS (app preflight path; saved tags and marked text read back; no PDF/UA compliance claim)')
  } finally {
    fs.rmSync(work, { recursive: true, force: true, maxRetries: 5 })
  }
} else {
  assert(process.env.WPT_DEV_USERDATA && process.env.WPT_DEV_SHOW_WINDOW === '0')
  if (process.argv.includes('--repeat-only')) {
    assert.equal(process.env.WPT_DEV_BINDER_SAVE_SEQUENCE, '[null]')
  }
  if (process.argv.includes('--repeat-only') || process.argv.includes('--transitions')) {
    // Count real requests without replacing the scripted save or cancel behavior.
    const handle = electron.ipcMain.handle.bind(electron.ipcMain)
    electron.ipcMain.handle = (channel, listener) => {
      if (channel !== 'dialog:saveBinderAs') return handle(channel, listener)
      handle(channel, (...args) => {
        chooserCalls++
        return listener(...args)
      })
    }
  }
  electron.app.once('browser-window-created', (_, win) => {
    win.webContents.once('did-finish-load', () => {
      run(win).then(
        () => electron.app.exit(0),
        (error) => {
          console.error(error)
          electron.app.exit(1)
        }
      )
    })
  })
  require('../out/main/index.js')
}

async function run(win) {
  const evaluate = (code) => win.webContents.executeJavaScript(code)
  async function until(condition, label, maxTicks = 600) {
    for (let i = 0; i < maxTicks; i++) {
      if (await evaluate(condition)) return
      await delay(50)
    }
    const snippet = await evaluate(`document.body ? document.body.innerText.slice(0, 700) : ''`).catch(() => '')
    throw new Error(`Timed out waiting for: ${label}\nPage text: ${snippet}`)
  }

  if (process.argv.includes('--repeat-only')) {
    const dbg = win.webContents.debugger
    dbg.attach('1.3')
    await dbg.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true })
    const enter = (type, autoRepeat = false) => dbg.sendCommand('Input.dispatchKeyEvent', {
      type, key: 'Enter', code: 'Enter', windowsVirtualKeyCode: 13, nativeVirtualKeyCode: 13,
      text: type === 'keyDown' ? '\r' : '', autoRepeat
    })
    await until("!!document.querySelector('.preflight-anyway')", 'Send anyway')
    await evaluate(`
      window.repeats = 0
      window.addEventListener('keydown', e => { if (e.repeat) window.repeats++ }, true)
      document.querySelector('.preflight-anyway').focus()
    `)
    const armed = "document.activeElement.matches('.preflight-anyway.armed')"
    await enter('keyDown')
    await until(armed, 'first Enter arms the focused button')
    for (let i = 0; i < 3; i++) {
      await enter('keyDown', true)
      assert.equal(await evaluate(armed), true, 'held Enter must leave Send anyway armed')
    }
    await enter('keyUp')
    assert.equal(await evaluate('window.repeats'), 3)
    assert.equal(chooserCalls, 0)
    await enter('keyDown')
    await enter('keyUp')
    await until("!document.querySelector('.preflight-anyway')", 'deliberate confirmation')
    for (let i = 0; !chooserCalls && i < 100; i++) await delay(50)
    assert.equal(chooserCalls, 1, 'only a fresh press may reach the scripted chooser')
    dbg.detach()
    console.log('PASS held Enter ignored, fresh Enter confirmed once, chooser canceled')
    return
  }

  const outPdf = process.env.WPT_DEV_BOOKMARK_INDEX_SAVE
  const dialogOpen = `!!document.querySelector('[role="dialog"][aria-label="Send-out readiness"]')`
  const setter = `((el, value) => {
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
      : el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
  })`
  const entries = (group) => `document.querySelectorAll('[role="group"][aria-label="${group}"] fieldset')`

  async function fill(group, index, labelStart, value) {
    await evaluate(`(() => {
      const entry = ${entries(group)}[${index}];
      if (!entry) throw new Error('No ${group} entry ${index}');
      const label = Array.from(entry.querySelectorAll('label')).find((l) => l.textContent.trim().startsWith(${JSON.stringify(labelStart)}));
      const control = label && label.querySelector('input, select, textarea');
      if (!control) throw new Error('No field ${labelStart} in ${group} entry ${index}');
      ${setter}(control, ${JSON.stringify(value)});
    })()`)
  }
  async function add(group, buttonId, count) {
    await evaluate(`document.getElementById(${JSON.stringify(buttonId)}).click()`)
    await until(`${entries(group)}.length === ${count}`, `${group} entry ${count} added`)
  }
  const clickFooter = (match) => evaluate(`(() => {
    const btn = Array.from(document.querySelectorAll('.preflight-actions button')).find((b) => ${match});
    if (!btn) return false;
    btn.click();
    return true;
  })()`)

  await until(`document.querySelectorAll('.page-slot').length === 2`, 'two-page PDF loaded')

  // Open Send-Out Preflight via the same shortcut a user uses.
  const dbg = win.webContents.debugger
  dbg.attach('1.3')
  try {
    const modMask = process.platform === 'darwin' ? 4 : 2
    for (const type of ['rawKeyDown', 'keyUp']) {
      await dbg.sendCommand('Input.dispatchKeyEvent', {
        type, key: 'e', code: 'KeyE', windowsVirtualKeyCode: 69, nativeVirtualKeyCode: 69, modifiers: modMask
      })
    }
  } finally {
    try { dbg.detach() } catch { /* ignore */ }
  }

  const optIn = `.preflight-accessible input[type="checkbox"]`
  await until(`!!document.querySelector('${optIn}')`, 'Send-out preflight accessible checkbox')
  assert.equal(await evaluate(`document.querySelector('${optIn}').checked`), false,
    'Tagged accessible export MUST remain opt-in (unchecked by default)')
  assert.equal(await evaluate(`!!document.querySelector('.preflight-structure')`), false,
    'Headings and tables entry stays hidden until the person opts in')

  await evaluate(`document.querySelector('${optIn}').click()`)
  await until(`!!document.querySelector('.preflight-accessible input[type="text"]') && !!document.getElementById('preflight-structure-add-heading')`,
    'title input and structure editor revealed')
  await evaluate(`${setter}(document.querySelector('.preflight-accessible input[type="text"]'), ${JSON.stringify(TITLE)})`)

  await add('Headings', 'preflight-structure-add-heading', 1)
  await fill('Headings', 0, 'Page number', '1')
  await fill('Headings', 0, 'Heading level', '1')
  await fill('Headings', 0, 'Exact heading text', 'North')
  await add('Headings', 'preflight-structure-add-heading', 2)
  await fill('Headings', 1, 'Page number', '2')
  await fill('Headings', 1, 'Heading level', '2')
  await fill('Headings', 1, 'Exact heading text', 'South')

  await add('Tables', 'preflight-structure-add-table', 1)
  await fill('Tables', 0, 'Page number', '1')
  await fill('Tables', 0, 'Table caption', 'Comparison')
  await fill('Tables', 0, 'Table data', tsv(NORTH_ROWS))
  await add('Tables', 'preflight-structure-add-table', 2)
  // First attempt: page 3 does not exist in this two-page binder.
  await fill('Tables', 1, 'Page number', '3')
  await fill('Tables', 1, 'Table caption', 'Comparison')
  await fill('Tables', 1, 'Table data', tsv(SOUTH_ROWS))
  await until(`document.querySelectorAll('.preflight-structure-table').length === 2`, 'both tables parsed')

  const attempt = async () => {
    const clicked = await clickFooter(`b.textContent.trim() === 'Continue to save' || b.textContent.includes('Send anyway')`)
    assert.equal(clicked, true, 'No export action button found')
  }
  await attempt()
  await until(`!!document.querySelector('.preflight-structure-summary')`, 'blocked-send summary for the invalid page')
  assert.equal(await evaluate(dialogOpen), true, 'a blocked send keeps the preflight open')
  assert.equal(fs.existsSync(outPdf), false, 'a blocked send must not write the copy')

  if (process.argv.includes('--transitions')) {
    const correctPage = async () => {
      await fill('Tables', 1, 'Page number', '2')
      await until(`!document.querySelector('.preflight-structure-summary')`, 'valid table page')
      if (await clickFooter(`b.textContent.trim() === 'Send anyway…'`)) {
        await until(`!!document.querySelector('.preflight-anyway.armed')`, 'confirmation armed')
      }
    }
    // Watch the committed attribute, not the value set by the input driver.
    // Clicking in the observer leaves no extra renderer round trip to sync state.
    async function sendOnChange(group, label, value, attribute, expected) {
      await evaluate(`(() => {
        const field = Array.from(${entries(group)}[1].querySelectorAll('label'))
          .find(l => l.textContent.trim().startsWith(${JSON.stringify(label)})).querySelector('input')
        window.qaClicked = false
        const observer = new MutationObserver(() => {
          if (field.getAttribute('${attribute}') !== ${JSON.stringify(expected)}) return
          observer.disconnect()
          const send = Array.from(document.querySelectorAll('.preflight-actions button'))
            .find(b => b.textContent.trim() === 'Continue to save' || b.textContent.includes('choose file'))
          if (!send || send.disabled) return
          window.qaClicked = true
          send.click()
        })
        observer.observe(field, { attributes: true, attributeFilter: ['${attribute}'] })
      })()`)
      await fill(group, 1, label, value)
      await until('window.qaClicked', 'immediate send after ' + label)
    }
    await correctPage()
    await sendOnChange('Tables', 'Page number', '3', 'aria-invalid', 'true')
    await until(`document.activeElement.matches('.preflight-structure-summary')`, 'blocked send focuses summary')
    assert.equal(await evaluate(dialogOpen), true)
    assert.equal(chooserCalls, 0, 'invalid table must not request a save path')
    assert.equal(fs.existsSync(outPdf), false, 'invalid table must not produce a copy')
    console.log('PASS valid to invalid: immediate send refused, summary focused, no copy')

    await correctPage()
    await sendOnChange('Headings', 'Exact heading text', 'Revised South Heading', 'value', 'Revised South Heading')
  } else {
    // Correct the page and send. A Send anyway path needs one more click to arm.
    // Submit as soon as the invalid-page summary clears. Waiting for another
    // renderer round trip can hide stale parent state on the first valid send.
    await evaluate(`(() => {
      const dialog = document.querySelector('[role="dialog"][aria-label="Send-out readiness"]')
      const observer = new MutationObserver(() => {
        if (dialog.querySelector('.preflight-structure-summary')) return
        observer.disconnect()
        const send = Array.from(dialog.querySelectorAll('.preflight-actions button'))
          .find(b => b.textContent.trim() === 'Continue to save' || b.textContent.includes('Send anyway'))
        window.qaCorrectedSend = Boolean(send && !send.disabled)
        send?.click()
      })
      observer.observe(dialog, { childList: true, subtree: true })
    })()`)
    await fill('Tables', 1, 'Page number', '2')
    await until(`!document.querySelector('.preflight-structure-summary')`, 'summary cleared after the correction')
    assert.equal(await evaluate('window.qaCorrectedSend'), true, 'the first valid send must be available')
  }
  let armedClicked = false
  for (let i = 0; i < 600; i++) {
    if (!(await evaluate(dialogOpen))) break
    assert.doesNotMatch(await evaluate(`document.querySelector('.status-text').textContent`),
      /Headings and tables need attention/, 'the corrected table must be used immediately')
    if (!armedClicked && await clickFooter(`b.textContent.includes('choose file')`)) armedClicked = true
    await delay(50)
  }
  await until(`!(${dialogOpen})`, 'Send-out preflight closed after export')

  for (let i = 0; i < 600; i++) {
    if (fs.existsSync(outPdf) && fs.statSync(outPdf).size > 0) {
      if (process.argv.includes('--transitions')) assert.equal(chooserCalls, 1, 'only the valid heading may save')
      return
    }
    await delay(50)
  }
  const status = await evaluate(`document.body.innerText.slice(0, 700)`).catch(() => '')
  throw new Error(`Send-out copy not written at ${outPdf}\nPage text: ${status}`)
}
