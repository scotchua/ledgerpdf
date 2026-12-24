/**
 * Hidden Electron regression test for CLF-5:
 * An unfinished text box with text is never replaced or dropped without asking,
 * across ALL five routes:
 *   1. Drawing another text box
 *   2. Changing tool (e.g. Rectangle)
 *   3. Changing comparison view (e.g. After)
 *   4. Changing page (Next)
 *   5. Changing file (Open Another PDF…)
 */
const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { setTimeout: delay } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const electron = require('electron')

const repoRoot = path.resolve(__dirname, '../..')
const py = path.join(repoRoot, 'engine', '.venv', process.platform === 'win32' ? path.join('Scripts', 'python.exe') : path.join('bin', 'python'))

if (!process.versions.electron) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ledgerpdf-ne-clf5-'))
  try {
    const srcA = path.join(dir, 'clf5-a.pdf')
    const srcB = path.join(dir, 'clf5-b.pdf')
    const gen = spawnSync(
      py,
      [
        '-c',
        `import sys, pikepdf
from pikepdf import Dictionary, Name
for outp, count in [(sys.argv[1], 2), (sys.argv[2], 1)]:
    pdf = pikepdf.Pdf.new()
    f1 = pdf.make_indirect(Dictionary(Type=Name('/Font'), Subtype=Name('/Type1'), BaseFont=Name('/Helvetica')))
    for i in range(count):
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.Resources = Dictionary(Font=Dictionary(F1=f1))
        pg.Contents = pdf.make_stream(f'BT /F1 11 Tf 1 0 0 1 72 700 Tm (CLF5 test page {i+1}.) Tj ET'.encode('ascii'))
    pdf.save(outp)`,
        srcA,
        srcB
      ],
      { encoding: 'utf-8' }
    )
    assert.equal(gen.status, 0, gen.stderr)

    const result = spawnSync(electron, [__filename], {
      cwd: path.resolve(__dirname, '..'),
      stdio: 'inherit',
      timeout: 120000,
      killSignal: 'SIGKILL',
      env: {
        ...process.env,
        WPT_DEV_SHOW_WINDOW: '0',
        WPT_DEV_REOPEN: srcA,
        WPT_DEV_USERDATA: path.join(dir, 'userdata'),
        WPT_TEST_NATIVE_EDIT_OPEN_PDF: srcA,
        WPT_CLF5_SRC_B: srcB,
        ELECTRON_RENDERER_URL: pathToFileURL(path.resolve(__dirname, '../out/renderer/index.html')).href
      }
    })
    if (result.error) throw result.error
    assert.equal(result.status, 0, 'verify-native-editor-clf5 failed')
    console.log('verify-native-editor-clf5: PASS (all 5 unfinished-textbox discard routes verified)')
  } finally {
    fs.rmSync(dir, { recursive: true, force: true, maxRetries: 5 })
  }
} else {
  assert(process.env.WPT_DEV_USERDATA && process.env.WPT_DEV_SHOW_WINDOW === '0')
  electron.app.once('browser-window-created', (_, win) => {
    win.webContents.once('did-finish-load', () => {
      run(win).then(
        () => electron.app.exit(0),
        (err) => {
          console.error(err)
          electron.app.exit(1)
        }
      )
    })
  })
  require('../out/main/index.js')
}

async function run(win) {
  const evaluate = (code) => win.webContents.executeJavaScript(code)
  async function until(condition, label, maxTicks = 300) {
    for (let i = 0; i < maxTicks; i++) {
      if (await evaluate(condition)) return
      await delay(50)
    }
    const snippet = await evaluate(`document.body ? document.body.innerText.slice(0, 400) : ''`).catch(() => '')
    throw new Error(`Timed out waiting for: ${label}\nPage text: ${snippet}`)
  }
  async function clickBtn(label, scope = '.ne-shell') {
    await until(
      `!!Array.from(document.querySelectorAll(${JSON.stringify(scope)} + ' button')).find(b => b.textContent.trim().includes(${JSON.stringify(label)}))`,
      `button ${label}`
    )
    await evaluate(`(() => {
      const b = Array.from(document.querySelectorAll(${JSON.stringify(scope)} + ' button')).find(b => b.textContent.trim().includes(${JSON.stringify(label)}));
      b.click();
    })()`)
  }
  async function dragCanvas(dx0, dy0, dx1, dy1) {
    for (const [type, dx, dy] of [['pointerdown', dx0, dy0], ['pointerup', dx1, dy1]]) {
      await evaluate(`(() => {
        const surf = document.querySelector('.ne-page-surface');
        const r = surf.getBoundingClientRect();
        surf.dispatchEvent(new PointerEvent('${type}', { bubbles: true, clientX: r.left + ${dx}, clientY: r.top + ${dy} }));
      })()`)
      await delay(40)
    }
  }

  // Open Edit PDF dialog
  await until(`document.querySelectorAll('.page-slot').length >= 1`, 'binder loaded')
  await evaluate(`document.querySelector('.pdf-tools-trigger').click()`)
  await until(`!!document.querySelector('.native-editor-trigger')`, 'Edit PDF menu trigger')
  await evaluate(`document.querySelector('.native-editor-trigger').click()`)
  await until(`!!document.querySelector('.ne-shell')`, 'Edit PDF dialog opened')
  await clickBtn('Choose PDF')
  await until(`document.querySelector('.ne-file-badge')?.textContent?.includes('clf5-a.pdf')`, 'clf5-a.pdf loaded')

  // Queue a quick paragraph edit and preview it so the After comparison view exists
  await until(`!!document.querySelector('.ne-obj-para')`, 'paragraph loaded')
  await evaluate(`document.querySelector('.ne-obj-para').click()`)
  await until(`!!document.querySelector('#ne-para-textarea')`, 'paragraph inspector')
  await evaluate(`(() => {
    const ta = document.querySelector('#ne-para-textarea');
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(ta, 'CLF5 ok.');
    ta.dispatchEvent(new Event('input', { bubbles: true }));
  })()`)
  await clickBtn('Queue Reflow Edit')
  await until(`document.body.innerText.includes('1 pending operation(s) queued')`, 'op queued')
  await clickBtn('Preview Changes')
  await until(`document.body.innerText.includes('Preview verified and ready to save.')`, 'preview ready')

  // Switch back to Edit view and create an unfinished text box WITH text
  await evaluate(`document.querySelector('[aria-label="Comparison view"] button:nth-child(1)').click()`)
  await until(`!!document.querySelector('.ne-page-surface')`, 'edit view active')
  await clickBtn('Text Box')
  await dragCanvas(80, 180, 260, 240)
  await until(`!!document.querySelector('.ne-new-textbox-textarea')`, 'new textbox created')
  const DRAFT = 'Unsaved draft text'
  await evaluate(`(() => {
    const ta = document.querySelector('.ne-new-textbox-textarea');
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(ta, ${JSON.stringify(DRAFT)});
    ta.dispatchEvent(new Event('input', { bubbles: true }));
  })()`)
  await until(`document.querySelector('.ne-new-textbox-textarea')?.value === ${JSON.stringify(DRAFT)}`, 'draft text entered')

  async function expectProtected(routeName, triggerFn) {
    await triggerFn()
    await until(
      `document.body.innerText.includes('Discard') && document.body.innerText.includes('Dismiss')`,
      `CLF-5 discard prompt for route "${routeName}"`
    )
    await clickBtn('Dismiss', '.ne-banner')
    await delay(80)
    const kept = await evaluate(`document.querySelector('.ne-new-textbox-textarea')?.value || ''`)
    assert.equal(kept, DRAFT, `CLF-5 failed: route "${routeName}" lost draft text after Dismiss`)
  }

  // Route 1: Draw another text box
  await expectProtected('draw another text box', async () => {
    await clickBtn('Text Box')
    await dragCanvas(100, 320, 280, 380)
  })

  // Route 2: Change tool (Rect)
  await expectProtected('change tool', async () => {
    await clickBtn('Rect')
  })

  // Route 3: Change comparison view (After)
  await expectProtected('change view', async () => {
    await evaluate(`document.querySelector('[aria-label="Comparison view"] button:nth-child(3)').click()`)
  })

  // Route 4: Change page (Next)
  await expectProtected('change page', async () => {
    await clickBtn('Next', '.ne-shell .ne-page-nav')
  })

  // Route 5: Change file (Open Another PDF…)
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = process.env.WPT_CLF5_SRC_B
  await expectProtected('change file', async () => {
    await clickBtn('Open Another PDF')
  })

  // Verify confirming Discard clears the draft and switches tool
  await clickBtn('Rect')
  await until(`document.body.innerText.includes('Discard edits')`, 'discard prompt before confirm')
  await clickBtn('Discard edits', '.ne-banner')
  await until(`!document.querySelector('.ne-new-textbox-textarea')`, 'draft cleared after confirm discard')
}
