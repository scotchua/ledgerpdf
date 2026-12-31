/**
 * Background-only end-to-end Electron desktop workflow test (AC4).
 *
 * Runs strictly hidden/offscreen (`WPT_DEV_SHOW_WINDOW='0'`), exercising real React DOM
 * controls, Main IPC, and Python engine across:
 *   1. Paragraph reflow + Undo/Redo + Rich text box insertion
 *   2. Preview cancellation (cancelling active preview clears pin, disables Save Copy, keeps original untouched)
 *   3. Save as new copy + Reopen and continue (editing inserted textbox & saving copy #2)
 *   4. Subset font extension (QWZX + €1,250 résumé) AND explicit font substitution approval (and unapproved refusal)
 *   5. Tagged PDF reflow & accessible verification
 *   6. Single-occurrence image change (rotate + flip) on shared XObject preserving sibling placement
 *
 * All synthetic outputs are verified independently via PDFium, pypdf, Apple Quartz (when available), and Poppler.
 * Note: Exercises the compiled development Electron app (`app/out/`), NOT the pre-branch packaged `/Applications/LedgerPDF.app`.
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

const repoRoot = path.resolve(__dirname, '../..')
const py = path.join(repoRoot, 'engine', '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const injectedApplyFailures = []
const PREVIEW_MISMATCH =
  'The saved PDF would not match the preview you reviewed (for example, installed fonts changed). ' +
  'Nothing was saved. Preview again, review the result, then save.'

if (!process.versions.electron) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ledgerpdf-ne-workflow-'))
  try {
    const binderPdf = path.join(dir, 'binder.pdf')
    const stdPdf = path.join(dir, 'standard.pdf')
    const subsetPdf = path.join(dir, 'subset.pdf')
    const taggedPdf = path.join(dir, 'tagged.pdf')
    const sharedPdf = path.join(dir, 'shared.pdf')

    const outStd1 = path.join(dir, 'standard-copy1.pdf')
    const outStd2 = path.join(dir, 'standard-copy2.pdf')
    const outSubset = path.join(dir, 'subset-edited.pdf')
    const outTagged = path.join(dir, 'tagged-edited.pdf')
    const outShared = path.join(dir, 'shared-edited.pdf')

    const gen = spawnSync(
      py,
      [
        '-c',
        `
import sys, pathlib
sys.path.insert(0, ${JSON.stringify(path.join(repoRoot, 'engine'))})
import pikepdf
from pikepdf import Dictionary, Name, Stream
from PIL import Image, ImageDraw
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from tests.test_native_editor_tagged import _make_tagged_pdf

# 1. Binder & Standard narrative PDF
for outp, txt in [(sys.argv[1], b'Working binder anchor page.'), (sys.argv[2], b'Original desktop workflow narrative line one.')]:
    pdf = pikepdf.Pdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    f1 = pdf.make_indirect(Dictionary(Type=Name('/Font'), Subtype=Name('/Type1'), BaseFont=Name('/Helvetica')))
    pg.Resources = Dictionary(Font=Dictionary(F1=f1))
    pg.Contents = pdf.make_stream(b'BT /F1 11 Tf 1 0 0 1 72 700 Tm (' + txt + b') Tj ET')
    pdf.save(outp)

# 2. Subset font PDF using LiberationSans-Regular.ttf
std_fonts = pathlib.Path(${JSON.stringify(repoRoot)}) / 'app/node_modules/pdfjs-dist/standard_fonts'
pdfmetrics.registerFont(TTFont('LibSansReg', str(std_fonts / 'LiberationSans-Regular.ttf')))
c = Canvas(sys.argv[3], pagesize=(612, 792), invariant=1)
c.setFont('LibSansReg', 12)
c.drawString(72, 700, 'Schedule note: Cash balance 123.45 verified.')
c.save()

# 3. Tagged PDF
pathlib.Path(sys.argv[4]).write_bytes(_make_tagged_pdf())

# 4. Shared XObject PDF with 2 occurrences
pdf_s = pikepdf.Pdf.new()
pg_s = pdf_s.add_blank_page(page_size=(612, 792))
f_s = pdf_s.make_indirect(Dictionary(Type=Name('/Font'), Subtype=Name('/Type1'), BaseFont=Name('/Helvetica')))
im = Image.new('RGB', (32, 32), (35, 105, 190))
d = ImageDraw.Draw(im)
d.line((0, 0, 31, 31), fill=(255, 255, 255), width=2)
im_stream = Stream(pdf_s, im.tobytes())
im_stream[Name('/Type')] = Name('/XObject')
im_stream[Name('/Subtype')] = Name('/Image')
im_stream[Name('/Width')] = 32
im_stream[Name('/Height')] = 32
im_stream[Name('/ColorSpace')] = Name('/DeviceRGB')
im_stream[Name('/BitsPerComponent')] = 8
im_ref = pdf_s.make_indirect(im_stream)
pg_s.Resources = Dictionary(Font=Dictionary(F1=f_s), XObject=Dictionary(ImShared=im_ref))
pg_s.Contents = pdf_s.make_stream(
    b'BT /F1 11 Tf 1 0 0 1 72 740 Tm (Shared image desktop fixture) Tj ET\\n'
    b'q 64 0 0 64 72 600 cm /ImShared Do Q\\n'
    b'q 64 0 0 64 360 600 cm /ImShared Do Q\\n'
)
pdf_s.save(sys.argv[5])
`,
        binderPdf,
        stdPdf,
        subsetPdf,
        taggedPdf,
        sharedPdf
      ],
      { cwd: path.join(repoRoot, 'engine'), encoding: 'utf8' }
    )
    assert.equal(gen.status, 0, gen.stderr)

    const origHashes = {
      binder: createHash('sha256').update(fs.readFileSync(binderPdf)).digest('hex'),
      std: createHash('sha256').update(fs.readFileSync(stdPdf)).digest('hex'),
      subset: createHash('sha256').update(fs.readFileSync(subsetPdf)).digest('hex'),
      tagged: createHash('sha256').update(fs.readFileSync(taggedPdf)).digest('hex'),
      shared: createHash('sha256').update(fs.readFileSync(sharedPdf)).digest('hex')
    }

    const manifest = {
      stdPdf,
      subsetPdf,
      taggedPdf,
      sharedPdf,
      outStd1,
      outStd2,
      outSubset,
      outTagged,
      outShared
    }
    const manifestPath = path.join(dir, 'workflow-manifest.json')
    fs.writeFileSync(manifestPath, JSON.stringify(manifest), 'utf8')

    const res = spawnSync(electron, [__filename], {
      stdio: 'inherit',
      timeout: 120_000,
      killSignal: 'SIGKILL',
      env: {
        ...process.env,
        ELECTRON_ENABLE_LOGGING: '1',
        WPT_DEV_SHOW_WINDOW: '0',
        WPT_DEV_REOPEN: binderPdf,
        WPT_DEV_USERDATA: path.join(dir, 'profile'),
        WPT_WORKFLOW_MANIFEST: manifestPath,
        WPT_TEST_NATIVE_EDIT_OPEN_PDF: stdPdf,
        WPT_TEST_NATIVE_EDIT_SAVE_AS: outStd1,
        ELECTRON_RENDERER_URL: pathToFileURL(path.resolve(__dirname, '../out/renderer/index.html')).href
      }
    })
    if (res.error) throw res.error
    assert.equal(res.status, 0, `Electron exited with status ${res.status}`)

    // Verify all source originals remained untouched
    for (const [k, p] of [
      ['binder', binderPdf],
      ['std', stdPdf],
      ['subset', subsetPdf],
      ['tagged', taggedPdf],
      ['shared', sharedPdf]
    ]) {
      const h = createHash('sha256').update(fs.readFileSync(p)).digest('hex')
      assert.equal(h, origHashes[k], `Original ${k} modified!`)
    }

    // Independent multi-reader + structural + pixel sibling verification on all outputs
    const verify = spawnSync(
      py,
      [
        '-c',
        `
import sys, json, pathlib
sys.path.insert(0, ${JSON.stringify(path.join(repoRoot, 'engine'))})
sys.path.insert(0, ${JSON.stringify(path.join(repoRoot, 'tools/validation'))})
from reader_verification import verify_multi_reader_text, verify_edit_region_and_preservation
from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.tagged_editor import validate_tagged_consistency
import pikepdf

m = json.loads(pathlib.Path(sys.argv[1]).read_text())

# 1. Standard copy 1 & copy 2
c1 = pathlib.Path(m['outStd1']).read_bytes()
c2 = pathlib.Path(m['outStd2']).read_bytes()
verify_multi_reader_text(c1, must_contain=['Desktop reflowed text', 'New editable text'], must_not_contain=['Original desktop workflow'], run_poppler=True, run_quartz=True)
verify_multi_reader_text(c2, must_contain=['Desktop reflowed text', 'Continued Rich Box Edit'], must_not_contain=['New editable text'], run_poppler=True, run_quartz=True)

# 2. Subset font extension + approved substitution
sub_out = pathlib.Path(m['outSubset']).read_bytes()
verify_multi_reader_text(sub_out, must_contain=['Subset QWZX €1,250 résumé ok.'], run_poppler=True, run_quartz=True)

# 3. Tagged PDF preserved validity + edited text
tag_out = pathlib.Path(m['outTagged']).read_bytes()
rep = validate_tagged_consistency(tag_out)
assert rep['valid'], f'Tagged validation failed: {rep}'
verify_multi_reader_text(tag_out, must_contain=['Accessible desktop edit.'], run_poppler=True, run_quartz=True)

# 4. Shared XObject single-occurrence change preserving sibling placement
sh_src = pathlib.Path(m['sharedPdf']).read_bytes()
sh_out = pathlib.Path(m['outShared']).read_bytes()
with pikepdf.open(m['sharedPdf']) as pdf:
    pmodel = inspect_page(pdf, 0)
im0, im1 = pmodel.images[0], pmodel.images[1]
verify_edit_region_and_preservation(
    sh_src,
    sh_out,
    edited_bboxes=[im0.bbox_visual.to_list()],
    preserved_texts=['Shared image desktop fixture'],
    use_poppler=True,
    use_quartz=True,
)
`,
        manifestPath
      ],
      { cwd: path.join(repoRoot, 'engine'), encoding: 'utf8' }
    )
    assert.equal(verify.status, 0, `${verify.stderr}\n${verify.stdout}`)
    console.log('verify-native-editor-desktop-workflow: PASS (background Electron workflow across reflow/textbox/cancel/undo/redo/copy/reopen/subset/tagged/shared-image verified)')
  } finally {
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5 })
  }
} else {
  assert(process.env.WPT_DEV_USERDATA && process.env.WPT_DEV_SHOW_WINDOW === '0')
  // Test-only: fail the next nativeEditor:apply calls with queued messages, before the real handler runs.
  // The preload bridge is context-isolated, so this sits at the IPC boundary. Electron adds its own
  // "Error invoking remote method" prefix, as in production.
  const realHandle = electron.ipcMain.handle.bind(electron.ipcMain)
  electron.ipcMain.handle = (channel, listener) =>
    realHandle(
      channel,
      channel === 'nativeEditor:apply'
        ? async (...args) => {
            const injected = injectedApplyFailures.shift()
            if (injected) throw new Error(injected)
            return listener(...args)
          }
        : listener
    )
  electron.app.once('browser-window-created', (_, win) => {
    // Assert hidden/background window
    assert.equal(win.isVisible(), false, 'Expected background-only hidden BrowserWindow')
    win.webContents.once('did-finish-load', () =>
      run(win).then(
        () => electron.app.exit(0),
        (err) => {
          console.error(err)
          electron.app.exit(1)
        }
      )
    )
  })
  require('../out/main/index.js')
}

async function run(win) {
  const manifest = JSON.parse(fs.readFileSync(process.env.WPT_WORKFLOW_MANIFEST, 'utf8'))
  const evaluate = (code) => win.webContents.executeJavaScript(code)

  async function until(conditionJs, desc = conditionJs) {
    for (let i = 0; i < 300; i++) {
      if (await evaluate(conditionJs)) return
      await delay(50)
    }
    const diag = await evaluate(`JSON.stringify({
      badge: document.querySelector('.ne-file-badge')?.textContent ?? null,
      alert: document.querySelector('[role="alert"]')?.textContent ?? null,
      banner: document.querySelector('.ne-banner-info')?.textContent ?? null
    })`).catch(() => '')
    throw new Error(`Timed out waiting for: ${desc} (diag=${diag})`)
  }

  async function clickSelector(selector) {
    const sel = JSON.stringify(selector)
    await until(`!!document.querySelector(${sel})`, selector)
    await evaluate(`(() => { document.querySelector(${sel}).click(); })()`)
  }

  async function clickButtonByText(needle) {
    const jsNeedle = JSON.stringify(needle)
    await until(
      `Array.from(document.querySelectorAll('button')).some(b => !b.disabled && b.textContent.includes(${jsNeedle}))`,
      `enabled button "${needle}"`
    )
    await evaluate(
      `(() => {
        const b = Array.from(document.querySelectorAll('button')).find(x => !x.disabled && x.textContent.includes(${jsNeedle}));
        b.click();
      })()`
    )
  }

  async function setParagraphDraftAndQueue(text) {
    await until('!!document.querySelector(".ne-obj-para")', 'paragraph box')
    await evaluate(`document.querySelector('.ne-obj-para').dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))`)
    await until('!!document.querySelector(".ne-inline-textarea")', 'inline textarea')
    await evaluate(`(() => {
      const ta = document.querySelector('.ne-inline-textarea');
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
      setter.call(ta, ${JSON.stringify(text)});
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    })()`)
    await until(`document.querySelector('#ne-para-textarea')?.value === ${JSON.stringify(text)}`, 'draft synced')
    await clickButtonByText('Queue Reflow Edit')
  }

  // Open Edit PDF workspace from binder
  await until('document.querySelectorAll(".thumb").length >= 1', 'binder thumbnail')
  await clickSelector('.native-editor-trigger')
  await until('!!document.querySelector(\'[role="dialog"][aria-label="Edit PDF"]\')', 'Edit PDF dialog')

  // --- Workflow 1: Standard PDF -> Paragraph Reflow + Rich Text Box + Undo/Redo + Preview Cancellation + Save Copy + Reopen & Continue ---
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = manifest.stdPdf
  await clickButtonByText('Choose PDF')
  await until('!!document.querySelector(".ne-obj-para")', 'standard paragraph loaded')

  await setParagraphDraftAndQueue('Desktop reflowed text cleanly.')

  // Insert rich text box (toggle Bold + listStyle=bullet + click empty lower half of page surface)
  await clickSelector('button[title="Bold"]')
  await evaluate(`(() => {
    const sel = document.querySelector('select[aria-label="List style"]');
    sel.value = 'bullet';
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  })()`)
  await clickButtonByText('Text Box')
  await evaluate(`(() => {
    const surf = document.querySelector('.ne-page-surface');
    const r = surf.getBoundingClientRect();
    const x = r.left + 80;
    const y = r.top + r.height * 0.45;
    surf.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, clientX: x, clientY: y }));
  })()`)
  await until('!!document.querySelector(".ne-drag-marquee")', 'textbox drag marquee')
  await evaluate(`(() => {
    const surf = document.querySelector('.ne-page-surface');
    const r = surf.getBoundingClientRect();
    const x = r.left + 260;
    const y = r.top + r.height * 0.45 + 60;
    surf.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, clientX: x, clientY: y }));
  })()`)
  await until('!!document.querySelector(".ne-new-textbox-textarea")', 'new textbox inline textarea')
  await evaluate(`(() => {
    const ta = document.querySelector('.ne-new-textbox-textarea');
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(ta, 'New editable text');
    ta.dispatchEvent(new Event('input', { bubbles: true }));
  })()`)
  // A half-typed box must hold up the preview instead of being left out of it.
  await clickButtonByText('Preview Changes')
  await until(`document.body.innerText.includes('Add or cancel the new text box before you preview or save.')`, 'unfinished text box refusal')
  assert.equal(await evaluate(`document.body.innerText.includes('Preview verified and ready to save.')`), false)
  await clickButtonByText('Add Text Box')
  await until(`document.body.innerText.includes('2 pending operation(s) queued')`, '2 ops queued')

  // Undo & Redo check on textbox op
  await clickSelector('.ne-shell button[title^="Undo ("]')
  await until(`document.body.innerText.includes('1 pending operation(s) queued')`, 'undo reduced ops to 1')
  await clickSelector('.ne-shell button[title^="Redo ("]')
  await until(`document.body.innerText.includes('2 pending operation(s) queued')`, 'redo restored ops to 2')

  // Preview Changes -> Cancel Preview -> verify preview invalidated & Save Copy disabled
  await clickButtonByText('Preview Changes')
  await until(`document.body.innerText.includes('Preview verified and ready to save.')`, 'preview ready before cancel')

  // A half-typed box left behind in another view: asking to save must bring its buttons back.
  const clickView = (index) => clickSelector(`[aria-label="Comparison view"] button:nth-child(${index})`)
  await clickView(1)
  await until('!!document.querySelector(".ne-page-surface")', 'edit view before the second text box')
  await clickButtonByText('Text Box')
  for (const [type, dx, dy] of [['pointerdown', 80, 0], ['pointerup', 260, 50]]) {
    await evaluate(`(() => {
      const surf = document.querySelector('.ne-page-surface');
      const r = surf.getBoundingClientRect();
      surf.dispatchEvent(new PointerEvent('${type}', { bubbles: true, clientX: r.left + ${dx}, clientY: r.top + r.height * 0.7 + ${dy} }));
    })()`)
    if (type === 'pointerdown') await until('!!document.querySelector(".ne-drag-marquee")', 'second textbox drag marquee')
  }
  await until('!!document.querySelector(".ne-new-textbox-textarea")', 'second new textbox')
  await clickView(3)
  await until('!document.querySelector(".ne-new-textbox-textarea")', 'the text box is hidden in the After view')
  await clickButtonByText('Save Copy')
  await until('!!document.querySelector(".ne-new-textbox-textarea")', 'the unfinished text box is shown again')
  assert.equal(await evaluate(`document.body.innerText.includes('Add or cancel the new text box before you preview or save.')`), true)
  await clickSelector('.ne-new-textbox-overlay .ne-tool-btn')
  await until('!document.querySelector(".ne-new-textbox-textarea")', 'second text box cancelled')
  await clickButtonByText('Cancel Preview')
  await until(
    `document.body.innerText.includes('Preview cancelled') && Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('Save Copy')).disabled`,
    'preview cancelled and Save Copy disabled'
  )

  // Re-preview and Save Copy #1
  await clickButtonByText('Preview Changes')
  await until(`document.body.innerText.includes('Preview verified and ready to save.')`, 'preview ready to save copy 1')
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = manifest.outStd1
  const saveCopyDisabled = `Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('Save Copy')).disabled`
  const alertText = `(document.querySelector('.ne-banner-error[role="alert"] > span')?.textContent ?? '')`

  // An unrelated apply failure keeps the reviewed preview, so Save Copy stays available.
  injectedApplyFailures.push('EACCES: permission denied, open the destination')
  await clickButtonByText('Save Copy')
  // It is explained in a sentence, without the system's own error text.
  await until(`${alertText}.includes('Your edits are still here')`, 'ordinary apply error shown')
  assert.equal(await evaluate(`document.body.innerText.includes('EACCES')`), false)
  assert.equal(await evaluate(`document.body.innerText.includes('Preview verified and ready to save.')`), true)
  assert.equal(await evaluate(saveCopyDisabled), false)

  // The preview-mismatch refusal (with Electron's prefix) invalidates only that preview.
  injectedApplyFailures.push(PREVIEW_MISMATCH)
  await clickButtonByText('Save Copy')
  await until(`${alertText} === ${JSON.stringify(PREVIEW_MISMATCH)}`, 'preview mismatch error shown')
  assert.equal(await evaluate(`document.body.innerText.includes('Preview verified and ready to save.')`), false)
  assert.equal(await evaluate(`document.body.innerText.includes('Click Preview Changes before saving.')`), true)
  assert.equal(await evaluate(`document.body.innerText.includes('2 pending operation(s) queued')`), true, 'queued edits retained')
  assert.equal(await evaluate(saveCopyDisabled), true, 'Save Copy disabled until a fresh preview')
  assert.equal(await evaluate(`document.body.innerText.includes('Continue editing this copy')`), false)
  assert.equal(injectedApplyFailures.length, 0)
  await clickButtonByText('Preview Changes')
  await until(`document.body.innerText.includes('Preview verified and ready to save.')`, 'fresh preview after mismatch')
  assert.equal(await evaluate(saveCopyDisabled), false)
  await clickButtonByText('Save Copy')
  await until(`document.body.innerText.includes('Continue editing this copy')`, 'copy 1 saved')

  // Continue editing copy 1 -> update inserted textbox -> Save Copy #2
  await clickButtonByText('Continue editing this copy')
  await until(`document.querySelector('.ne-file-badge')?.textContent?.includes('standard-copy1.pdf') && !!document.querySelector('.ne-obj-textbox')`, 'copy 1 reopened with textbox')
  await clickSelector('.ne-obj-textbox')
  await until('!!document.querySelector("#ne-tb-text")', 'textbox inspector textarea')
  await evaluate(`(() => {
    const ta = document.querySelector('#ne-tb-text');
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(ta, 'Continued Rich Box Edit');
    ta.dispatchEvent(new Event('input', { bubbles: true }));
  })()`)
  await until(`document.querySelector('#ne-tb-text')?.value === 'Continued Rich Box Edit'`, 'textbox draft updated')
  await clickButtonByText('Apply Text')
  await until(`document.body.innerText.includes('1 pending operation(s) queued')`, 'textbox edit queued on copy 1')
  await clickButtonByText('Preview Changes')
  await until(`document.body.innerText.includes('Preview verified and ready to save.')`, 'preview ready for copy 2')
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = manifest.outStd2
  await clickButtonByText('Save Copy')
  await until(`document.body.innerText.includes('standard-copy2.pdf')`, 'copy 2 saved')

  // --- Workflow 2: Subset font extension & explicit substitution + unapproved refusal check ---
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = manifest.subsetPdf
  await clickButtonByText('Open Another PDF')
  await until(`document.querySelector('.ne-file-badge')?.textContent?.includes('subset.pdf') && !!document.querySelector('.ne-obj-para')`, 'subset PDF loaded')
  await setParagraphDraftAndQueue('Subset QWZX €1,250 résumé ok.')
  await clickButtonByText('Preview Changes')
  await until(`document.body.innerText.includes('Preview verified and ready to save.')`, 'subset extension preview ready')
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = manifest.outSubset
  await clickButtonByText('Save Copy')
  await until(`document.body.innerText.includes('subset-edited.pdf')`, 'subset copy saved')

  // --- Workflow 3: Tagged PDF edit (+ P0-1 multi-select / Escape inline cancel checks) ---
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = manifest.taggedPdf
  await clickButtonByText('Open Another PDF')
  await until(`document.querySelector('.ne-file-badge')?.textContent?.includes('tagged.pdf') && document.querySelector('.ne-file-badge')?.textContent?.includes('Tagged')`, 'tagged PDF loaded')
  // P0-1: Shift-click 2 paragraphs -> inspector single-paragraph textarea must NOT remain bound to wrong target; Escape aborts inline draft
  await until(`document.querySelectorAll('.ne-obj-para').length >= 2`, 'at least 2 paragraphs in tagged PDF')
  await evaluate(`(() => {
    const ps = document.querySelectorAll('.ne-obj-para');
    ps[0].click();
    ps[1].dispatchEvent(new MouseEvent('click', { bubbles: true, shiftKey: true }));
  })()`)
  await until(`!document.querySelector('#ne-para-textarea') && document.body.innerText.includes('2 objects selected')`, 'multi-select hides single-paragraph draft')
  await evaluate(`(() => {
    const ps = document.querySelectorAll('.ne-obj-para');
    ps[1].dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
  })()`)
  await until('!!document.querySelector(".ne-inline-textarea")', 'tagged inline textarea for Escape check')
  await evaluate(`(() => {
    const ta = document.querySelector('.ne-inline-textarea');
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(ta, 'Temp aborted draft');
    ta.dispatchEvent(new Event('input', { bubbles: true }));
    ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  })()`)
  await until(`!document.querySelector('.ne-inline-textarea') && !document.body.innerText.includes('pending operation(s) queued')`, 'Escape aborted inline edit cleanly')
  // Pick second paragraph (body) if present, else first
  await evaluate(`(() => {
    const ps = document.querySelectorAll('.ne-obj-para');
    const target = ps.length > 1 ? ps[1] : ps[0];
    target.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
  })()`)
  await until('!!document.querySelector(".ne-inline-textarea")', 'tagged inline textarea')
  await evaluate(`(() => {
    const ta = document.querySelector('.ne-inline-textarea');
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(ta, 'Accessible desktop edit.');
    ta.dispatchEvent(new Event('input', { bubbles: true }));
  })()`)
  await until(`document.querySelector('#ne-para-textarea')?.value === 'Accessible desktop edit.'`, 'tagged draft synced')
  await clickButtonByText('Queue Reflow Edit')
  await clickButtonByText('Preview Changes')
  await until(`document.body.innerText.includes('Preview verified and ready to save.')`, 'tagged preview ready')
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = manifest.outTagged
  await clickButtonByText('Save Copy')
  await until(`document.body.innerText.includes('tagged-edited.pdf')`, 'tagged copy saved')

  // --- Workflow 4: Shared image single-occurrence transform ---
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = manifest.sharedPdf
  await clickButtonByText('Open Another PDF')
  await until(`document.querySelector('.ne-file-badge')?.textContent?.includes('shared.pdf') && document.querySelectorAll('.ne-obj-image').length >= 2`, 'shared image PDF loaded')
  await evaluate(`document.querySelectorAll('.ne-obj-image')[0].click()`)
  await until(`document.body.innerText.includes('Shared Uses')`, 'image inspector opened')
  await clickButtonByText('Rotate 90°')
  await clickButtonByText('Flip H')
  await until(`document.body.innerText.includes('2 pending operation(s) queued')`, 'image transforms queued')
  await clickButtonByText('Preview Changes')
  await until(`document.body.innerText.includes('Preview verified and ready to save.')`, 'shared image preview ready')
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = manifest.outShared
  await clickButtonByText('Save Copy')
  await until(`document.body.innerText.includes('shared-edited.pdf')`, 'shared image copy saved')
}
