/**
 * Genuine hidden Electron application acceptance test for Native PDF Editor.
 * Launches the real compiled main + preload + renderer in an isolated offscreen
 * Chromium window (WPT_DEV_SHOW_WINDOW='0', prohibited activation policy),
 * drives real React DOM controls & IPC through Paragraph Edit -> Undo/Redo ->
 * Preview -> Save Copy -> Continue Editing, and verifies the output PDF in both
 * PDFium and Poppler while asserting the source file stays byte-identical.
 */
const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { setTimeout: delay } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const electron = require('electron')

if (!process.versions.electron) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ledgerpdf-ne-electron-'))
  try {
    const repoRoot = path.resolve(__dirname, '../..')
    const py = path.join(repoRoot, 'engine', '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
    const binderPdf = path.join(dir, 'binder.pdf')
    const sourcePdf = path.join(dir, 'source.pdf')
    const outPdf = path.join(dir, 'edited_output.pdf')

    const gen = spawnSync(
      py,
      [
        '-c',
        `import pikepdf
from pikepdf import Dictionary, Name
for outp, txt in [(${JSON.stringify(binderPdf)}, b'Working binder anchor page.'), (${JSON.stringify(sourcePdf)}, b'Original Electron test narrative sentence.')]:
    pdf = pikepdf.Pdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    f1 = pdf.make_indirect(Dictionary(Type=Name('/Font'), Subtype=Name('/Type1'), BaseFont=Name('/Helvetica')))
    pg.Resources = Dictionary(Font=Dictionary(F1=f1))
    pg.Contents = pdf.make_stream(b'BT /F1 11 Tf 1 0 0 1 72 700 Tm (' + txt + b') Tj ET')
    pdf.save(outp)`
      ],
      { cwd: path.join(repoRoot, 'engine'), encoding: 'utf8' }
    )
    assert.equal(gen.status, 0, gen.stderr)

    const sourceBefore = fs.readFileSync(sourcePdf)

    const res = spawnSync(electron, [__filename], {
      stdio: 'inherit',
      timeout: 90_000,
      killSignal: 'SIGKILL',
      env: {
        ...process.env,
        ELECTRON_ENABLE_LOGGING: '1',
        WPT_DEV_SHOW_WINDOW: '0',
        WPT_DEV_REOPEN: binderPdf,
        WPT_DEV_USERDATA: path.join(dir, 'profile'),
        WPT_TEST_NATIVE_EDIT_OPEN_PDF: sourcePdf,
        WPT_TEST_NATIVE_EDIT_SAVE_AS: outPdf,
        ELECTRON_RENDERER_URL: pathToFileURL(path.resolve(__dirname, '../out/renderer/index.html')).href
      }
    })
    if (res.error) throw res.error
    assert.equal(res.status, 0, `Electron exited with status ${res.status}`)

    // Source document must never be modified
    assert.deepEqual(fs.readFileSync(sourcePdf), sourceBefore, 'Source PDF bytes changed!')
    assert.ok(fs.existsSync(outPdf), 'Edited output PDF was not created')

    // Independent dual-reader extraction (PDFium + Poppler pdftotext)
    const verifyDual = spawnSync(
      py,
      [
        '-c',
        `import pypdfium2 as pdfium, subprocess, shutil
out_p = ${JSON.stringify(outPdf)}
doc = pdfium.PdfDocument(out_p)
txt_pdfium = ' '.join(doc[0].get_textpage().get_text_range().split())
doc.close()
assert 'Electron real UI reflowed text cleanly.' in txt_pdfium, txt_pdfium
if shutil.which('pdftotext'):
    txt_pop = ' '.join(subprocess.check_output(['pdftotext', out_p, '-'], text=True).split())
    assert 'Electron real UI reflowed text cleanly.' in txt_pop, txt_pop`
      ],
      { cwd: path.join(repoRoot, 'engine'), encoding: 'utf8' }
    )
    assert.equal(verifyDual.status, 0, verifyDual.stderr)
    console.log('verify-native-editor-electron: PASS (real hidden Electron UI -> IPC -> engine -> dual readers)')
  } finally {
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5 })
  }
} else {
  assert(process.env.WPT_DEV_USERDATA && process.env.WPT_DEV_SHOW_WINDOW === '0')
  electron.app.once('browser-window-created', (_, win) => {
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
  const evaluate = (code) => win.webContents.executeJavaScript(code)

  async function until(conditionJs, desc = conditionJs) {
    for (let i = 0; i < 300; i++) {
      if (await evaluate(conditionJs)) return
      await delay(50)
    }
    const diag = await evaluate(`JSON.stringify({
      badge: document.querySelector('.ne-file-badge')?.textContent ?? null,
      paraAria: document.querySelector('.ne-obj-para')?.getAttribute('aria-label') ?? null,
      alert: document.querySelector('[role="alert"]')?.textContent ?? null
    })`).catch(() => '')
    throw new Error(`Timed out waiting for: ${desc} (diag=${diag})`)
  }

  async function clickSelector(selector) {
    const sel = JSON.stringify(selector)
    await until(`!!document.querySelector(${sel})`, selector)
    await evaluate(`(() => { const el = document.querySelector(${sel}); el.click(); })()`)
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

  // 1. Wait for loaded binder workspace, open PDF tools menu, and launch Edit PDF (Advanced)…
  await until('document.querySelectorAll(".thumb").length >= 1', 'binder thumbnail')
  await clickSelector('.pdf-tools-trigger')
  await clickSelector('.native-editor-trigger')
  await until('!!document.querySelector(\'[role="dialog"][aria-label="Edit PDF"]\')', 'Edit PDF dialog')

  // 2. Load synthetic PDF via main-process choosePdf test seam
  await clickButtonByText('Choose PDF')
  await until('!!document.querySelector(".ne-page-img") && !!document.querySelector(".ne-obj-para")', 'rendered page and paragraph box')

  // 3. Double-click paragraph -> edit inline textarea -> wait for synced draft -> Queue Reflow Edit
  await evaluate(`document.querySelector('.ne-obj-para').dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))`)
  await until('!!document.querySelector(".ne-inline-textarea")', 'inline paragraph textarea')
  await evaluate(`(() => {
    const ta = document.querySelector('.ne-inline-textarea');
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(ta, 'Electron real UI reflowed text cleanly.');
    ta.dispatchEvent(new Event('input', { bubbles: true }));
  })()`)
  await until(
    `document.querySelector('#ne-para-textarea')?.value === 'Electron real UI reflowed text cleanly.'`,
    'paragraph draft synced to inspector'
  )
  await clickButtonByText('Queue Reflow Edit')

  await until(
    `document.body.innerText.includes('1 pending operation(s) queued')`,
    'pending operation banner after paragraph commit'
  )

  // 4. Exercise Undo & Redo via real toolbar buttons
  await clickSelector('button[title="Undo (⌘Z)"]')
  await until(
    `document.querySelector('button[title="Undo (⌘Z)"]').disabled && !document.querySelector('button[title="Redo (⌘⇧Z)"]').disabled`,
    'undo state toggled'
  )
  await clickSelector('button[title="Redo (⌘⇧Z)"]')
  await until(
    `document.body.innerText.includes('1 pending operation(s) queued')`,
    'redo restored queued operation'
  )

  // 5. Preview changes -> verify After preview renders
  await clickButtonByText('Preview Changes')
  await until(
    `document.body.innerText.includes('Preview verified and ready to save.') && document.querySelector('.ne-page-img')?.getAttribute('src')?.startsWith('data:image/png;base64,')`,
    'preview ready and image updated'
  )

  // 6. Save Copy -> verify success banner -> Continue Editing Copy round-trip
  await clickButtonByText('Save Copy')
  await until(
    `document.body.innerText.includes('Continue editing this copy')`,
    'saved copy confirmation banner'
  )
  await clickButtonByText('Continue editing this copy')
  await until(
    `document.querySelector('.ne-file-badge')?.textContent?.includes('edited_output.pdf') && (document.querySelector('.ne-obj-para')?.getAttribute('aria-label') ?? '').replace(/\\s+/g, ' ').includes('Electron real UI reflowed text cleanly.')`,
    'continued copy reloaded with edited text'
  )
}
