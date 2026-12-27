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
    const alignSourcePdf = path.join(dir, 'align_source.pdf')
    const alignOutPdf = path.join(dir, 'align_output.pdf')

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
    pdf.save(outp)

pdf2 = pikepdf.Pdf.new()
f2 = pdf2.make_indirect(Dictionary(Type=Name('/Font'), Subtype=Name('/Type1'), BaseFont=Name('/Helvetica')))
pg0 = pdf2.add_blank_page(page_size=(612, 792))
pg0.Resources = Dictionary(Font=Dictionary(F1=f2))
pg0.Contents = pdf2.make_stream(
    b'BT /F1 11 Tf\\n'
    b'1 0 0 1 72 700 Tm (Longer first line establishing column width.) Tj\\n'
    b'1 0 0 1 72 685 Tm (Short line.) Tj\\n'
    b'1 0 0 1 72 600 Tm (Second paragraph for Shift-click focus test.) Tj\\n'
    b'ET\\n'
)
pg1 = pdf2.add_blank_page(page_size=(612, 792))
pg1.Resources = Dictionary(Font=Dictionary(F1=f2))
pg1.Contents = pdf2.make_stream(b'BT /F1 11 Tf 1 0 0 1 72 700 Tm (Unrelated page two anchor.) Tj ET')
pdf2.save(${JSON.stringify(alignSourcePdf)})`
      ],
      { cwd: path.join(repoRoot, 'engine'), encoding: 'utf8' }
    )
    assert.equal(gen.status, 0, gen.stderr)

    const sourceBefore = fs.readFileSync(sourcePdf)
    const alignSourceBefore = fs.readFileSync(alignSourcePdf)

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
        WPT_TEST_ALIGN_OPEN_PDF: alignSourcePdf,
        WPT_TEST_ALIGN_SAVE_AS: alignOutPdf,
        ELECTRON_RENDERER_URL: pathToFileURL(path.resolve(__dirname, '../out/renderer/index.html')).href
      }
    })
    if (res.error) throw res.error
    assert.equal(res.status, 0, `Electron exited with status ${res.status}`)

    // Source documents must never be modified
    assert.deepEqual(fs.readFileSync(sourcePdf), sourceBefore, 'Source PDF bytes changed!')
    assert.deepEqual(fs.readFileSync(alignSourcePdf), alignSourceBefore, 'Align source PDF bytes changed!')
    assert.ok(fs.existsSync(outPdf), 'Edited output PDF was not created')
    assert.ok(fs.existsSync(alignOutPdf), 'Aligned output PDF was not created')

    // Independent dual-reader extraction (PDFium + Poppler pdftotext) & alignment placement check
    const verifyDual = spawnSync(
      py,
      [
        '-c',
        `import pikepdf, pypdfium2 as pdfium, subprocess, shutil
from workpaper_engine.native_editor.content_parser import inspect_page
out_p = ${JSON.stringify(outPdf)}
doc = pdfium.PdfDocument(out_p)
txt_pdfium = ' '.join(doc[0].get_textpage().get_text_range().split())
doc.close()
assert 'Electron real UI reflowed text cleanly.' in txt_pdfium, txt_pdfium
if shutil.which('pdftotext'):
    txt_pop = ' '.join(subprocess.check_output(['pdftotext', out_p, '-'], text=True).split())
    assert 'Electron real UI reflowed text cleanly.' in txt_pop, txt_pop

with pikepdf.open(${JSON.stringify(alignSourcePdf)}) as p_src, pikepdf.open(${JSON.stringify(alignOutPdf)}) as p_out:
    m_src0 = inspect_page(p_src, 0)
    m_out0 = inspect_page(p_out, 0)
    m_out1 = inspect_page(p_out, 1)
    src_p0 = m_src0.paragraphs[0]
    out_p0 = m_out0.paragraphs[0]
    assert out_p0.text == src_p0.text, (out_p0.text, src_p0.text)
    assert out_p0.lines[1].left_x > src_p0.lines[1].left_x + 40.0, (src_p0.lines[1].left_x, out_p0.lines[1].left_x)
    assert abs(out_p0.lines[1].right_x - out_p0.lines[0].right_x) <= 2.0
    assert m_out0.paragraphs[1].text == m_src0.paragraphs[1].text
    assert 'Unrelated page two anchor.' in m_out1.paragraphs[0].text`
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
  const recordedPreviewOps = []
  const pickerResults = []
  let lastInspectResult = null
  let resumePicker
  const pickerPause = new Promise((resolve) => { resumePicker = resolve })
  const openedOriginals = []
  const closedSources = []
  let resumeOpening
  const openingPause = new Promise((resolve) => { resumeOpening = resolve })
  const origHandle = electron.ipcMain.handle.bind(electron.ipcMain)
  electron.ipcMain.handle = (channel, listener) => {
    if (channel === 'nativeEditor:choosePdf') {
      return origHandle(channel, async (...args) => {
        await pickerPause
        const result = await listener(...args)
        pickerResults.push(result)
        return result
      })
    }
    if (channel === 'nativeEditor:openOriginal') {
      return origHandle(channel, async (...args) => {
        await openingPause
        const result = await listener(...args)
        openedOriginals.push(result.sourceId)
        return result
      })
    }
    if (channel === 'nativeEditor:close') {
      return origHandle(channel, async (event, sourceId) => {
        const result = await listener(event, sourceId)
        closedSources.push(sourceId)
        return result
      })
    }
    if (channel === 'nativeEditor:preview') {
      return origHandle(channel, (event, sourceId, pageIndex, expectedSha, operations, scale) => {
        recordedPreviewOps.push(operations)
        return listener(event, sourceId, pageIndex, expectedSha, operations, scale)
      })
    }
    if (channel === 'nativeEditor:inspect') {
      return origHandle(channel, async (...args) => {
        const result = await listener(...args)
        lastInspectResult = result
        return result
      })
    }
    return origHandle(channel, listener)
  }
  electron.app.once('browser-window-created', (_, win) => {
    win.webContents.once('did-finish-load', () =>
      run(win, { recordedPreviewOps, pickerResults, resumePicker, resumeOpening, openedOriginals, closedSources, getLastInspect: () => lastInspectResult }).then(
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

async function run(win, hooks) {
  const evaluate = (code) => win.webContents.executeJavaScript(code)

  async function until(conditionJs, desc = conditionJs) {
    for (let i = 0; i < 300; i++) {
      if (await evaluate(conditionJs)) return
      await delay(50)
    }
    const diag = await evaluate(`JSON.stringify({
      activeElement: document.activeElement && {
        tag: document.activeElement.tagName,
        id: document.activeElement.id,
        classes: [...document.activeElement.classList],
        inDialog: Boolean(document.activeElement.closest('.ne-overlay'))
      },
      dialogPresent: Boolean(document.querySelector('.ne-overlay')),
      menuOpen: Boolean(document.querySelector('.pdf-tools-menu')),
      binderInert: document.querySelector('.app')?.inert ?? null,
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

  async function clickEditorButton(label, scope = '.ne-shell') {
    const candidates = `Array.from(document.querySelectorAll(${JSON.stringify(scope + ' button')})).filter(
      b => b.textContent.trim() === ${JSON.stringify(label)} && !b.disabled && b.getAttribute('aria-disabled') !== 'true'
    )`
    await until(`(${candidates}).length === 1`, `one enabled Edit PDF button "${label}" in ${scope}`)
    await evaluate(`(${candidates})[0].click()`)
  }

  // Send Chromium key events directly to the hidden renderer. Enter carries
  // its return character so Chromium runs the focused button's native action.
  const input = win.webContents.debugger
  input.attach('1.3')
  const keys = {
    ArrowDown: { code: 'ArrowDown', windowsVirtualKeyCode: 40 },
    Enter: { code: 'Enter', windowsVirtualKeyCode: 13 },
    Escape: { code: 'Escape', windowsVirtualKeyCode: 27 },
    Tab: { code: 'Tab', windowsVirtualKeyCode: 9 },
    z: { code: 'KeyZ', windowsVirtualKeyCode: 90 },
    b: { code: 'KeyB', windowsVirtualKeyCode: 66 }
  }
  async function pressKey(key, modifiers = 0) {
    const event = { ...keys[key], key, modifiers }
    const text = key === 'Enter' ? '\r' : ''
    await input.sendCommand('Input.dispatchKeyEvent', {
      ...event,
      type: text ? 'keyDown' : 'rawKeyDown',
      text,
      unmodifiedText: text
    })
    await input.sendCommand('Input.dispatchKeyEvent', { ...event, type: 'keyUp' })
  }
  // CDP modifier mask: Shift = 8, Command = 4, Control = 2.
  const shift = 8
  const primary = process.platform === 'darwin' ? 4 : 2

  const editorChooser = "document.querySelector('.ne-header-left button')"
  const chooserFocused = `document.activeElement === ${editorChooser} && ${editorChooser} !== null`
  const openerFocused =
    "document.activeElement.matches('.pdf-tools-trigger') && !document.querySelector('.ne-overlay') && !document.querySelector('.app').inert"

  async function openEditor() {
    await evaluate("document.querySelector('.pdf-tools-trigger').focus()")
    await pressKey('ArrowDown')
    await until("document.activeElement.matches('.native-editor-trigger')", 'advanced editor item focused')
    await pressKey('Enter')
    await until("!!document.querySelector('.ne-overlay')", 'Enter opened Edit PDF')
    await until(chooserFocused, 'Choose PDF focused on open')
  }

  async function checkTabWrap() {
    await evaluate(`${editorChooser}.focus()`)
    await pressKey('Tab', shift)
    await until(`document.activeElement.closest('.ne-overlay') && !(${chooserFocused})`, 'Shift+Tab wraps inside editor')
    await pressKey('Tab')
    await until(chooserFocused, 'Tab wraps back to PDF picker')
  }

  // 1. Open a fresh editor from the binder and check real keyboard focus.
  await until('document.querySelectorAll(".thumb").length >= 1', 'binder thumbnail')
  await openEditor()
  await checkTabWrap()
  await pressKey('Escape')
  // The binder's own document is still being opened here, held by the test.
  await until(openerFocused, 'Escape returned focus to PDF tools')
  assert.equal(hooks.openedOriginals.length, 0, 'Escape closed the editor while its document was still opening')
  hooks.resumeOpening()
  for (let i = 0; i < 300 && !hooks.closedSources.length; i++) await delay(50)
  assert.equal(hooks.openedOriginals.length, 1)
  assert.deepEqual(hooks.closedSources, hooks.openedOriginals, 'a document that finished opening after Escape is released')
  await openEditor()

  // 2. Keep the real picker IPC pending to test containment while busy.
  await pressKey('Enter')
  try {
    await until(`${editorChooser}.getAttribute('aria-disabled') === 'true'`, 'picker is pending')
    await checkTabWrap()
    await pressKey('Escape')
    assert.equal(await evaluate(chooserFocused), true, 'Escape during inspection keeps the editor open')
    assert.equal(await evaluate(`(() => {
      document.querySelector('.review-binder-button').focus()
      document.querySelector('.bm-add').focus()
      return ${chooserFocused}
    })()`), true, 'review and bookmark controls cannot take focus behind editor')
    const bookmarksBefore = await evaluate("document.querySelectorAll('.bm-row').length")
    await pressKey('b', primary)
    win.webContents.send('menu:action', 'review')
    await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
    assert.equal(await evaluate("!!document.querySelector('.review-drawer')"), false, 'native Review is blocked')
    assert.equal(await evaluate("document.querySelectorAll('.bm-row').length"), bookmarksBefore, 'bookmark shortcut is blocked')
  } finally {
    hooks.resumePicker()
  }
  await until('!!document.querySelector(".ne-page-img") && !!document.querySelector(".ne-obj-para")', 'rendered page and paragraph box')
  await checkTabWrap()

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
  await clickSelector('.ne-shell button[title^="Undo ("]')
  await until(
    `document.querySelector('.ne-shell button[title^="Undo ("]').disabled && !document.querySelector('.ne-shell button[title^="Redo ("]').disabled`,
    'undo state toggled'
  )
  await clickSelector('.ne-shell button[title^="Redo ("]')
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

  // Choosing a source must preserve the accepted preview until a replacement is confirmed.
  const unchangedPreview = await evaluate(`document.querySelector('.ne-page-img').getAttribute('src')`)
  const originalSourcePath = process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF
  const invalidSourcePath = path.join(path.dirname(originalSourcePath), 'invalid_source.pdf')
  fs.writeFileSync(invalidSourcePath, 'This is not a PDF.')
  const waitForPicker = () => until(
    `document.querySelector('.ne-header-left button')?.getAttribute('aria-disabled') === 'false'`,
    'source picker and inspection returned'
  )
  const expectReadyPreview = async () => {
    assert.equal(await evaluate(`document.querySelector('.ne-page-img').getAttribute('src')`), unchangedPreview)
    assert.equal(await evaluate(`document.body.innerText.includes('Preview verified and ready to save.')`), true)
    assert.equal(await evaluate(`document.querySelector('.ne-shell button[title^="Undo ("]')?.disabled`), false)
    assert.equal(await evaluate(`Array.from(document.querySelectorAll('.ne-shell button')).find(
      b => b.textContent.trim() === 'Save Copy…'
    )?.disabled`), false)
  }

  const completedPicks = hooks.pickerResults.length
  await clickEditorButton('Open Another PDF…')
  await waitForPicker()
  assert.equal(hooks.pickerResults.length, completedPicks + 1)
  assert.ok(hooks.pickerResults.at(-1)?.sourceId, 'same-file reselect reached the real picker handler')
  await expectReadyPreview()
  assert.equal(await evaluate(`document.body.innerText.includes('Discard edits')`), false)

  // Without a scripted path, the real IPC handler calls the background dialog
  // stub, which supplies Electron's cancellation response without a window.
  delete process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF
  try {
    await clickEditorButton('Open Another PDF…')
    await waitForPicker()
    assert.equal(hooks.pickerResults.length, completedPicks + 2)
    assert.equal(hooks.pickerResults.at(-1), null, 'the picker handler returned cancellation')
    await expectReadyPreview()
    assert.equal(await evaluate(`!!document.querySelector('.ne-shell [role="alert"]')`), false)
    assert.equal(await evaluate(`document.querySelector('.ne-shell').innerText.includes('Discard edits')`), false)
  } finally {
    process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = originalSourcePath
  }

  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = invalidSourcePath
  await clickEditorButton('Open Another PDF…')
  await until(`!!document.querySelector('.ne-banner-error')`, 'invalid replacement was refused')
  await waitForPicker()
  await expectReadyPreview()
  await clickEditorButton('Dismiss')

  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = process.env.WPT_TEST_ALIGN_OPEN_PDF
  await clickEditorButton('Open Another PDF…')
  await until(`document.body.innerText.includes('Discard them to open align_source.pdf?')`, 'visible source discard prompt')
  await waitForPicker()
  await clickEditorButton('Dismiss')
  await expectReadyPreview()
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = originalSourcePath

  await clickEditorButton('Close', '.ne-shell .ne-header-right')
  await until(`document.body.innerText.includes('Discard them to close the editor?')`, 'visible close discard prompt')
  await clickEditorButton('Dismiss')
  await expectReadyPreview()
  await clickEditorButton('Close', '.ne-shell .ne-header-right')
  await until(`document.body.innerText.includes('Discard them to close the editor?')`, 'dismissed Close warns again')
  await until(
    "document.activeElement.closest('.ne-banner-info') && document.activeElement.textContent.trim() === 'Dismiss'",
    'discard prompt initially focuses keeping edits'
  )
  await pressKey('Escape')
  await until(`!document.body.innerText.includes('Discard edits')`, 'Escape disarmed the discard prompt')
  await expectReadyPreview()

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

  // 7a. A character the PDF's font lacks is asked about on every edit, never replaced silently
  const typeParagraph = async (text) => {
    await evaluate(`document.querySelector('.ne-obj-para').dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))`)
    await until('!!document.querySelector(".ne-inline-textarea")', 'inline textarea for the font question')
    await evaluate(`(() => {
      const ta = document.querySelector('.ne-inline-textarea');
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
      setter.call(ta, ${JSON.stringify(text)});
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    })()`)
    await until(`document.querySelector('#ne-para-textarea')?.value === ${JSON.stringify(text)}`, 'draft synced')
    await clickButtonByText('Queue Reflow Edit')
  }
  const fontQuestion = `document.querySelector('[data-ne-font-question]')`
  const expectFontQuestion = async () => {
    await clickButtonByText('Preview Changes')
    await until(`${fontQuestion}?.textContent.includes("LedgerPDF can't add “→” in Helvetica")`, 'font question')
    await until(`document.activeElement.textContent.trim() === "Don't change the font"`, 'the safe answer has focus')
    await pressKey('Tab')
    assert.equal(await evaluate(`document.activeElement === ${fontQuestion}?.querySelector('button')`), true,
      'Tab wraps to the first font choice')
    await pressKey('Tab', shift)
    assert.equal(await evaluate(`document.activeElement.textContent.trim()`), "Don't change the font",
      'Shift+Tab wraps to the safe answer')
    await pressKey('z', primary)
    assert.equal(await evaluate(`!!${fontQuestion} && document.body.innerText.includes('1 pending operation(s) queued')`), true,
      'Undo cannot remove the edit while the font choice is pending')
  }
  await typeParagraph('Electron → done.')
  await expectFontQuestion()
  assert.equal(await evaluate(`document.body.innerText.includes('Preview verified and ready to save.')`), false)
  await pressKey('Escape')
  await until(`!${fontQuestion} && document.body.innerText.includes('The font was not changed.')`, 'Escape means no')
  assert.equal(await evaluate(`document.body.innerText.includes('1 pending operation(s) queued')`), true)
  await expectFontQuestion()
  await clickEditorButton('Use Liberation Sans', '[data-ne-font-question]')
  await until(`document.body.innerText.includes('Preview verified and ready to save.')`, 'preview after the yes')
  assert.equal(hooks.recordedPreviewOps.at(-1)[0].approvedSubstitution, 'Liberation Sans')
  await clickSelector('.ne-shell button[title^="Undo ("]')
  await evaluate(`Array.from(document.querySelectorAll('button')).find((x) => x.textContent.trim() === 'Edit').click()`)
  await typeParagraph('Electron → again.')
  await expectFontQuestion()
  assert.equal(hooks.recordedPreviewOps.at(-1).at(-1).approvedSubstitution, undefined, 'a yes covers one edit')

  // 7. Inspector alignment-only edit (same wording) & genuine no-op guard
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = process.env.WPT_TEST_ALIGN_OPEN_PDF
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = process.env.WPT_TEST_ALIGN_SAVE_AS
  await clickButtonByText('Open Another PDF')
  await until(`document.body.innerText.includes('Discard them to open align_source.pdf?')`, 'unsaved edit warns')
  await pressKey('Escape')
  await until(`!!${fontQuestion}`, 'restored pending font question')
  assert.equal(await evaluate(`document.activeElement.textContent.trim()`), "Don't change the font",
    'dismissing the file change restores the safe font answer')
  await clickButtonByText('Open Another PDF')
  await until(`document.body.innerText.includes('Discard them to open align_source.pdf?')`, 'second source choice warns')
  await clickEditorButton('Discard edits')
  await until(
    `document.querySelector('.ne-file-badge')?.textContent?.includes('align_source.pdf') && document.querySelectorAll('.ne-obj-para').length === 2`,
    'align_source.pdf loaded with two paragraphs'
  )
  const alignInspect = hooks.getLastInspect()
  assert.ok(alignInspect && alignInspect.page.paragraphs.length === 2)
  const p0Align = alignInspect.page.paragraphs[0]
  const p0AlignEditable = p0Align.flowText ?? p0Align.text.replace(/\n+/g, ' ')

  // Select paragraph 0 and verify Queue Reflow Edit is disabled for genuine no-op
  await evaluate(`document.querySelectorAll('.ne-obj-para')[0].click()`)
  await until(`document.querySelector('#ne-para-textarea')?.value === ${JSON.stringify(p0AlignEditable)}`, 'p0 selected in inspector')
  const noopDisabled = await evaluate(`(() => {
    const b = Array.from(document.querySelectorAll('button')).find(x => x.textContent.includes('Queue Reflow Edit'));
    return Boolean(b && b.disabled);
  })()`)
  assert.equal(noopDisabled, true, 'Queue Reflow Edit must be disabled when text and alignment are unchanged')

  // Change alignment to right without modifying wording -> Queue Reflow Edit must enable and queue alignment
  await evaluate(`(() => {
    const sel = document.querySelector('select[aria-label="Paragraph alignment"]');
    const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set;
    setter.call(sel, 'right');
    sel.dispatchEvent(new Event('change', { bubbles: true }));
  })()`)
  await clickButtonByText('Queue Reflow Edit')
  await until(
    `document.body.innerText.includes('1 pending operation(s) queued')`,
    'alignment-only edit queued'
  )
  await clickButtonByText('Preview Changes')
  await until(
    `document.body.innerText.includes('Preview verified and ready to save.')`,
    'alignment-only preview verified'
  )
  const alignPreviewOps = hooks.recordedPreviewOps.at(-1)
  assert.equal(alignPreviewOps.length, 1)
  assert.equal(alignPreviewOps[0].kind, 'replace_paragraph')
  assert.equal(alignPreviewOps[0].paragraphId, p0Align.id)
  assert.equal(alignPreviewOps[0].text, p0AlignEditable)
  assert.equal(alignPreviewOps[0].alignment, 'right')

  await clickButtonByText('Save Copy')
  await until(
    `document.body.innerText.includes('Continue editing this copy')`,
    'aligned copy saved'
  )

  // 8. Inline typing -> Shift-click another paragraph with real focus transfer, plus Escape cancellation
  const savedAlignmentSession = hooks.getLastInspect()
  await clickEditorButton('Open Another PDF…')
  await until(
    `document.querySelector('.ne-file-badge')?.textContent?.includes('align_source.pdf') &&
      document.querySelectorAll('.ne-obj-para').length === 2 &&
      !document.body.innerText.includes('pending operation(s) queued') &&
      !document.body.innerText.includes('Continue editing this copy') &&
      document.querySelector('.ne-shell button[title^="Undo ("]')?.disabled`,
    'reloaded align_source.pdf cleanly for Shift-click test'
  )
  const shiftInspect = hooks.getLastInspect()
  assert.notEqual(shiftInspect.sourceId, savedAlignmentSession.sourceId, 'saved working session was replaced')
  assert.equal(shiftInspect.sha256, savedAlignmentSession.sha256, 'reloaded the exact original PDF')
  const p0Shift = shiftInspect.page.paragraphs[0]

  // Double-click paragraph 0, focus inline textarea, type text
  await evaluate(`document.querySelectorAll('.ne-obj-para')[0].dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))`)
  await until('!!document.querySelector(".ne-inline-textarea")', 'inline textarea for p0')
  await evaluate(`(() => {
    const ta = document.querySelector('.ne-inline-textarea');
    ta.focus();
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(ta, 'Inline text owned by paragraph zero.');
    ta.dispatchEvent(new Event('input', { bubbles: true }));
  })()`)
  const taFocused = await evaluate(`document.activeElement?.classList.contains('ne-inline-textarea') === true`)
  assert.equal(taFocused, true, 'Inline textarea must hold focus before Shift-click')

  // Locate paragraph 1 center in viewport and dispatch real Chromium Shift-click (real focus transfer)
  const p1Pt = await evaluate(`(() => {
    const el = Array.from(document.querySelectorAll('.ne-obj-para')).find(
      (n) => (n.getAttribute('aria-label') || '').includes('Second paragraph')
    );
    el.scrollIntoView({ block: 'center', inline: 'center' });
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
  })()`)
  await evaluate(`document.addEventListener('click', event => {
    window.nativeEditorShiftClick = {
      shifted: event.shiftKey,
      trusted: event.isTrusted,
      targetAria: event.target.closest('.ne-obj-para')?.getAttribute('aria-label') ?? null
    }
  }, { capture: true, once: true })`)
  const mouse = { ...p1Pt, button: 'left', clickCount: 1, modifiers: shift }
  await input.sendCommand('Input.dispatchMouseEvent', { ...mouse, type: 'mousePressed', buttons: 1 })
  await until(
    `!document.querySelector('.ne-inline-textarea') && document.body.innerText.includes('1 pending operation(s) queued')`,
    'Shift-press blurred inline editor and queued commit'
  )
  const pressedTarget = await evaluate(`({
    focused: document.activeElement?.getAttribute('aria-label') ?? null,
    hit: document.elementFromPoint(${p1Pt.x}, ${p1Pt.y})?.closest('.ne-obj-para')?.getAttribute('aria-label') ?? null
  })`)
  await input.sendCommand('Input.dispatchMouseEvent', { ...mouse, type: 'mouseReleased', buttons: 0 })
  assert.ok(
    pressedTarget.focused?.includes('Second paragraph') && pressedTarget.hit === pressedTarget.focused,
    `Queueing the inline edit should preserve the pressed and focused paragraph, got ${JSON.stringify(pressedTarget)}`
  )
  // Blur can commit on mouse down. Sample selection only after the renderer has
  // processed mouse release and had a chance to render the resulting click.
  await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
  const focusAndSelection = await evaluate(`({
    activeAria: document.activeElement?.getAttribute('aria-label') ?? null,
    activeTag: document.activeElement?.tagName ?? null,
    activeClass: document.activeElement?.className ?? null,
    click: window.nativeEditorShiftClick ?? null,
    hitAria: document.elementFromPoint(${p1Pt.x}, ${p1Pt.y})?.closest('.ne-obj-para')?.getAttribute('aria-label') ?? null,
    selectedCount: document.querySelectorAll('.ne-obj-para.selected').length
  })`)
  assert.ok(
    focusAndSelection.click?.trusted && focusAndSelection.click.shifted &&
      focusAndSelection.click.targetAria?.includes('Second paragraph'),
    `Expected a trusted Shift-click on paragraph 1, got ${JSON.stringify(focusAndSelection)}`
  )
  assert.ok(
    focusAndSelection.activeAria && focusAndSelection.activeAria.includes('Second paragraph'),
    `Expected real focus transfer to paragraph 1, got ${JSON.stringify(focusAndSelection)}`
  )
  assert.equal(
    focusAndSelection.selectedCount, 2,
    `Shift-click should add paragraph 1 to selection, got ${JSON.stringify(focusAndSelection)}`
  )

  await clickButtonByText('Preview Changes')
  await until(
    `document.body.innerText.includes('Preview verified and ready to save.')`,
    'Shift-click commit preview verified'
  )
  const shiftPreviewOps = hooks.recordedPreviewOps.at(-1)
  assert.equal(shiftPreviewOps.length, 1)
  assert.equal(shiftPreviewOps[0].kind, 'replace_paragraph')
  assert.equal(shiftPreviewOps[0].paragraphId, p0Shift.id)
  assert.equal(shiftPreviewOps[0].text, 'Inline text owned by paragraph zero.')

  await clickEditorButton('Next', '.ne-shell .ne-page-nav')
  await until(`document.body.innerText.includes('Discard them to switch to page 2?')`, 'visible page discard prompt')
  await clickEditorButton('Dismiss')
  await clickEditorButton('Next', '.ne-shell .ne-page-nav')
  await until(`document.body.innerText.includes('Discard them to switch to page 2?')`, 'dismissed page change warns again')
  assert.equal(await evaluate(`document.querySelector('.ne-file-badge').textContent.includes('Page 1 / 2')`), true)
  assert.equal(await evaluate(`document.body.innerText.includes('Preview verified and ready to save.')`), true)
  await clickEditorButton('Dismiss')

  // Undo, switch back to Edit view mode, then verify Escape cancels inline typing without queuing anything
  await clickSelector('.ne-shell button[title^="Undo ("]')
  await until(
    `document.querySelector('.ne-shell button[title^="Undo ("]')?.disabled === true && !document.body.innerText.includes('pending operation(s) queued')`,
    'undo cleared queued operation before Escape test'
  )
  await evaluate(`(() => {
    const b = Array.from(document.querySelectorAll('button')).find((x) => x.textContent.trim() === 'Edit');
    b.click();
  })()`)
  await until(`document.querySelectorAll('.ne-obj-para').length === 2`, 'Edit view mode restored with two paragraphs')
  await evaluate(`(() => {
    const el = Array.from(document.querySelectorAll('.ne-obj-para')).find(
      (n) => (n.getAttribute('aria-label') || '').includes('Longer first line')
    );
    el.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));
  })()`)
  await until('!!document.querySelector(".ne-inline-textarea")', 'inline textarea reopened for Escape test')
  await evaluate(`(() => {
    const ta = document.querySelector('.ne-inline-textarea');
    ta.focus();
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(ta, 'Escape must cancel this draft.');
    ta.dispatchEvent(new Event('input', { bubbles: true }));
  })()`)
  await pressKey('Escape')
  await until(`!document.querySelector('.ne-inline-textarea')`, 'Escape closed inline editor')
  await until(chooserFocused, 'Escape leaves focus on a live editor control')
  await delay(100)
  const afterEscape = await evaluate(`({
    hasPending: document.body.innerText.includes('pending operation(s) queued'),
    undoDisabled: document.querySelector('.ne-shell button[title^="Undo ("]')?.disabled === true
  })`)
  assert.equal(afterEscape.hasPending, false, 'Escape must not queue any operation')
  assert.equal(afterEscape.undoDisabled, true, 'Undo must remain disabled after Escape cancel')

  await clickSelector('.ne-shell button[title^="Redo ("]')
  await until(`document.body.innerText.includes('pending operation(s) queued')`, 'redo restored the edits')
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = originalSourcePath
  await clickEditorButton('Open Another PDF…')
  await until(`document.body.innerText.includes('Discard them to open source.pdf?')`, 'explicit replacement prompt')
  assert.equal(await evaluate(`document.querySelector('.ne-file-badge').textContent.includes('align_source.pdf')`), true)
  await waitForPicker()
  await clickEditorButton('Discard edits')
  await until(
    `document.querySelector('.ne-file-badge').textContent.trim().startsWith('source.pdf') &&
      !document.body.innerText.includes('pending operation(s) queued') &&
      document.querySelector('.ne-shell button[title^="Undo ("]')?.disabled`,
    'explicit confirmation replaced the source and cleared edits'
  )
  await pressKey('Escape')
  await until(openerFocused, 'closing after inspecting an active PDF restores PDF tools')
  input.detach()
}
