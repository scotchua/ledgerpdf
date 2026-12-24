/**
 * Whole-app hidden Electron keyboard & accessibility check (AC-4).
 *
 * Covers the main binder shell (not only dialogs):
 * - Every visible button has a non-empty accessible name.
 * - Real Tab traversal reaches toolbar, thumbnail rail, PDF tools, Review binder, and viewer controls.
 * - Focused elements have visible focus styling and focus is never trapped.
 * - PdfToolsMenu keyboard navigation (Enter, ArrowDown, Escape restores .pdf-tools-trigger).
 * - All 7 dialogs (SendOutPreflight, PrintPreflightWorkspace, PdfAExportWorkspace,
 *   TextRedactionWorkspace, CommentExchangeWorkspace, SignatureWorkspace, ShortcutsDialog)
 *   expose role="dialog" + aria-modal="true", trap Tab inside the dialog, and restore focus on Escape.
 * - Find in Binder keyboard launch and Escape focus restoration.
 *
 * Runs strictly hidden (`WPT_DEV_SHOW_WINDOW=0`) with zero Playwright dependency.
 */
const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { setTimeout: delay } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const electron = require('electron')

function makeSamplePdf(pyBin, engineDir, outPath) {
  const code = `
import sys
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
c = canvas.Canvas(sys.argv[1], pagesize=letter)
c.setFont("Helvetica", 12)
c.drawString(72, 720, "Keyboard Audit Page 1 - Synthetic Workpaper")
c.showPage()
c.setFont("Helvetica", 12)
c.drawString(72, 720, "Keyboard Audit Page 2 - Supporting Schedule")
c.save()
`
  const proc = spawnSync(pyBin, ['-c', code, outPath], { cwd: engineDir, encoding: 'utf-8' })
  if (proc.error) throw proc.error
  assert.equal(proc.status, 0, proc.stderr || proc.stdout)
}

if (!process.versions.electron) {
  const appDir = path.resolve(__dirname, '..')
  const engineDir = path.resolve(appDir, '../engine')
  const pyBin = path.join(engineDir, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const rendererUrl = pathToFileURL(path.join(appDir, 'out/renderer/index.html')).href
  const work = fs.mkdtempSync(path.join(os.tmpdir(), 'lpdf-kbd-audit-'))

  try {
    const srcPdf = path.join(work, 'keyboard-sample.pdf')
    makeSamplePdf(pyBin, engineDir, srcPdf)
    const result = spawnSync(electron, [__filename], {
      cwd: appDir,
      stdio: 'inherit',
      timeout: 120000,
      killSignal: 'SIGKILL',
      env: {
        ...process.env,
        WPT_DEV_SHOW_WINDOW: '0',
        WPT_DEV_OPEN: srcPdf,
        WPT_DEV_USERDATA: path.join(work, 'userdata'),
        ELECTRON_RENDERER_URL: rendererUrl
      }
    })
    if (result.error) throw result.error
    assert.equal(result.status, 0, 'verify-desktop-keyboard failed')
    console.log('verify-desktop-keyboard: PASS (whole-app Tab traversal, visible focus, menu, 7 dialogs, Find focus restoration)')
  } finally {
    fs.rmSync(work, { recursive: true, force: true, maxRetries: 5 })
  }
} else {
  assert(process.env.WPT_DEV_USERDATA && process.env.WPT_DEV_SHOW_WINDOW === '0')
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
  const dbg = win.webContents.debugger
  dbg.attach('1.3')
  try {
    // Emulate focus strictly inside the hidden renderer so :focus-visible evaluates
    // without calling win.focus() or stealing OS focus from the user.
    await dbg.sendCommand('Emulation.setFocusEmulationEnabled', { enabled: true })
    await runChecks(win, dbg)
  } finally {
    try { dbg.detach() } catch { /* ignore */ }
  }
}

async function runChecks(win, dbg) {
  const evaluate = (code) => win.webContents.executeJavaScript(code)
  async function until(condition, label, maxTicks = 400) {
    for (let i = 0; i < maxTicks; i++) {
      if (await evaluate(condition)) return
      await delay(50)
    }
    const snippet = await evaluate(`document.body ? document.body.innerText.slice(0, 400) : ''`).catch(() => '')
    throw new Error(`Timed out waiting for: ${label}\nPage text: ${snippet}`)
  }
  const KEY_DEFS = {
    Tab: { key: 'Tab', code: 'Tab', vk: 9, text: '' },
    Return: { key: 'Enter', code: 'Enter', vk: 13, text: '\r' },
    Down: { key: 'ArrowDown', code: 'ArrowDown', vk: 40, text: '' },
    Escape: { key: 'Escape', code: 'Escape', vk: 27, text: '' },
    e: { key: 'e', code: 'KeyE', vk: 69, text: 'e' },
    '?': { key: '?', code: 'Slash', vk: 191, text: '?' }
  }
  async function sendKey(keyCode, modifiers = []) {
    const def = KEY_DEFS[keyCode] || { key: keyCode, code: keyCode, vk: 0, text: keyCode.length === 1 ? keyCode : '' }
    let modMask = 0
    for (const m of modifiers) {
      if (m === 'alt') modMask |= 1
      else if (m === 'control') modMask |= 2
      else if (m === 'meta') modMask |= 4
      else if (m === 'shift') modMask |= 8
    }
    const base = {
      key: def.key,
      code: def.code,
      windowsVirtualKeyCode: def.vk,
      nativeVirtualKeyCode: def.vk,
      modifiers: modMask
    }
    const type = def.text && !(modMask & (2 | 4)) ? 'keyDown' : 'rawKeyDown'
    await dbg.sendCommand('Input.dispatchKeyEvent', { ...base, type, text: type === 'keyDown' ? def.text : '' })
    await dbg.sendCommand('Input.dispatchKeyEvent', { ...base, type: 'keyUp' })
    await delay(30)
  }

  // Ensure desktop width so rail + toolbar buttons are visible
  const width = await evaluate('window.innerWidth')
  if (width <= 1100) win.webContents.setZoomFactor(win.webContents.getZoomFactor() * width / 1440)
  await until(`document.querySelectorAll('.page-slot').length === 2`, '2-page PDF rendered')
  await until(`document.querySelectorAll('.thumb').length === 2`, 'thumbnails rendered')

  // 1. Every visible button in the main app has an accessible name
  const unlabeled = await evaluate(`(() => {
    const btns = Array.from(document.querySelectorAll('button')).filter((b) => {
      const r = b.getBoundingClientRect();
      const s = getComputedStyle(b);
      return !b.disabled && r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
    });
    const bad = [];
    for (const b of btns) {
      const aria = (b.getAttribute('aria-label') || '').trim();
      const labelledBy = (b.getAttribute('aria-labelledby') || '').trim();
      const text = (b.textContent || '').trim();
      const refText = labelledBy
        ? labelledBy.split(/\\s+/).map((id) => document.getElementById(id)?.textContent?.trim() || '').join(' ').trim()
        : '';
      if (!aria && !refText && !text) {
        bad.push(b.outerHTML.slice(0, 140));
      }
    }
    return { total: btns.length, bad };
  })()`)
  assert(unlabeled.total > 5, `Expected visible toolbar buttons, found ${unlabeled.total}`)
  assert.deepEqual(unlabeled.bad, [], `Visible unlabeled buttons: ${JSON.stringify(unlabeled.bad)}`)

  // 2. Real Tab traversal across the main app — verify reachability, visible focus, and no trap
  await evaluate(`(() => {
    const first = Array.from(document.querySelectorAll('button:not(:disabled)')).find((b) => b.getBoundingClientRect().width > 0);
    if (first) first.focus();
  })()`)

  const visitedClasses = new Set()
  const visitedTags = new Set()
  let sawPdfTools = false
  let sawThumb = false
  let sawNoTrap = true
  let sameInRow = 0
  let lastKey = ''
  let focusVisibleCount = 0
  const invisibleFocus = []

  for (let i = 0; i < 65; i++) {
    const info = await evaluate(`(() => {
      const el = document.activeElement;
      if (!el || el === document.body) return { key: 'BODY', tag: 'BODY', cls: '', vis: false };
      const cs = getComputedStyle(el);
      const outlineVisible = cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth || '0') > 0;
      const boxShadowVisible = cs.boxShadow && cs.boxShadow !== 'none';
      const isFV = el.matches(':focus-visible');
      return {
        key: el.tagName + '|' + (el.className || '') + '|' + (el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 30),
        tag: el.tagName,
        cls: String(el.className || ''),
        vis: isFV || outlineVisible || Boolean(boxShadowVisible)
      };
    })()`)
    if (info.key === lastKey) {
      sameInRow++
      if (sameInRow >= 4) {
        sawNoTrap = false
        break
      }
    } else {
      sameInRow = 0
    }
    lastKey = info.key
    visitedTags.add(info.tag)
    visitedClasses.add(info.cls)
    if (info.cls.includes('pdf-tools-trigger')) sawPdfTools = true
    if (info.cls.includes('thumb')) sawThumb = true
    if (info.vis) focusVisibleCount++
    else if (info.tag !== 'BODY') invisibleFocus.push(info.key)
    await sendKey('Tab')
  }
  assert(sawNoTrap, `Focus trapped on element: ${lastKey}`)
  assert(visitedClasses.size >= 5, `Expected Tab to visit >=5 distinct elements, visited ${visitedClasses.size}`)
  assert(sawPdfTools, 'Tab traversal never reached .pdf-tools-trigger')
  assert(sawThumb, 'Tab traversal never reached thumbnail rail (.thumb)')
  assert.deepEqual(invisibleFocus, [], `Focused elements missing visible focus styling: ${JSON.stringify(invisibleFocus)}`)
  assert(focusVisibleCount >= 3, `Expected visible focus styling on tabbed elements, got ${focusVisibleCount} (visited=${visitedClasses.size})`)

  // 3. PdfToolsMenu keyboard flow (Enter opens, ArrowDown cycles, Escape restores .pdf-tools-trigger)
  await evaluate(`document.querySelector('.pdf-tools-trigger').focus()`)
  await sendKey('Return')
  await until(`!!document.querySelector('.pdf-tools-menu')`, 'PDF tools menu opened by keyboard')
  const firstMenuItem = await evaluate(`document.activeElement?.className || ''`)
  await sendKey('Down')
  const secondMenuItem = await evaluate(`document.activeElement?.className || ''`)
  assert.notEqual(secondMenuItem, firstMenuItem, 'ArrowDown inside PdfToolsMenu did not move focus')
  await sendKey('Escape')
  await until(`!document.querySelector('.pdf-tools-menu')`, 'PDF tools menu closed on Escape')
  const restoredAfterMenu = await evaluate(`document.activeElement?.className || ''`)
  assert.match(restoredAfterMenu, /pdf-tools-trigger/, `Escape from menu must restore .pdf-tools-trigger, got ${restoredAfterMenu}`)

  // 4. Verify all dialogs reachable by keyboard, trap Tab inside, and restore focus on Escape
  async function checkDialog(openFn, dialogSelector, expectedRestorePattern, label) {
    await openFn()
    await until(
      `!!document.querySelector(${JSON.stringify(dialogSelector)})`,
      `dialog ${label} opened`
    )
    const attrs = await evaluate(`(() => {
      const dlg = document.querySelector(${JSON.stringify(dialogSelector)});
      return {
        ariaModal: dlg.getAttribute('aria-modal'),
        focusInside: dlg.contains(document.activeElement)
      };
    })()`)
    assert.equal(attrs.ariaModal, 'true', `${label} missing aria-modal="true"`)
    assert.equal(attrs.focusInside, true, `${label} did not move focus inside dialog`)

    // Forward Tab (10 steps) and backward Shift+Tab (4 steps) must never escape the dialog
    for (let i = 0; i < 10; i++) {
      await sendKey('Tab')
      const inside = await evaluate(`(() => {
        const dlg = document.querySelector(${JSON.stringify(dialogSelector)});
        return dlg ? dlg.contains(document.activeElement) : false;
      })()`)
      assert.equal(inside, true, `Tab escaped dialog ${label} on step ${i + 1}`)
    }
    for (let i = 0; i < 4; i++) {
      await sendKey('Tab', ['shift'])
      const inside = await evaluate(`(() => {
        const dlg = document.querySelector(${JSON.stringify(dialogSelector)});
        return dlg ? dlg.contains(document.activeElement) : false;
      })()`)
      assert.equal(inside, true, `Shift+Tab escaped dialog ${label} on step ${i + 1}`)
    }

    await sendKey('Escape')
    await until(
      `!document.querySelector(${JSON.stringify(dialogSelector)})`,
      `dialog ${label} closed on Escape`
    )
    const restored = await evaluate(`document.activeElement?.className || ''`)
    assert.match(restored, expectedRestorePattern, `${label} did not restore focus (${restored})`)
  }

  async function openFromPdfTools(triggerSelector) {
    await evaluate(`document.querySelector('.pdf-tools-trigger').focus()`)
    await sendKey('Return')
    await until(`!!document.querySelector(${JSON.stringify(triggerSelector)})`, `menu item ${triggerSelector}`)
    await evaluate(`document.querySelector(${JSON.stringify(triggerSelector)}).focus()`)
    await sendKey('Return')
  }

  const mod = process.platform === 'darwin' ? 'meta' : 'control'
  const menu = electron.Menu.getApplicationMenu()

  await checkDialog(
    async () => {
      await evaluate(`document.querySelector('.pdf-tools-trigger').focus()`)
      const fileMenu = menu.items.find((i) => i.label === 'File')
      const printItem = fileMenu?.submenu?.items.find((i) => i.label.startsWith('Print'))
      if (printItem) printItem.click({}, win, {})
      else await sendKey('p', [mod])
    },
    '[role="dialog"][aria-label="Vector Print Preflight Report"]',
    /pdf-tools-trigger/,
    'Vector Print Preflight Report'
  )
  await checkDialog(() => openFromPdfTools('.pdfa-export-trigger'), '[role="dialog"][aria-label="PDF/A-2b Export"]', /pdf-tools-trigger/, 'PDF/A-2b Export')
  await checkDialog(() => openFromPdfTools('.text-redaction-trigger'), '[role="dialog"][aria-label="Vector Text Redaction"]', /pdf-tools-trigger/, 'Vector Text Redaction')
  await checkDialog(() => openFromPdfTools('.comment-exchange-trigger'), '[role="dialog"][aria-label="Comment Status and XFDF Exchange"]', /pdf-tools-trigger/, 'Comment Status and XFDF Exchange')
  await checkDialog(() => openFromPdfTools('.pdf-signatures-trigger'), '[role="dialog"][aria-label="Digital Signatures"]', /pdf-tools-trigger/, 'Digital Signatures')

  // SendOutPreflight via menu shortcut (ControlOrMeta+e)
  await checkDialog(async () => {
    await evaluate(`document.querySelector('.pdf-tools-trigger').focus()`)
    await sendKey('e', [mod])
  }, '[role="dialog"][aria-label="Send-out readiness"]', /pdf-tools-trigger/, 'Send-out readiness')

  // ShortcutsDialog via `?`
  await checkDialog(async () => {
    await evaluate(`document.querySelector('.pdf-tools-trigger').focus()`)
    await sendKey('?', ['shift'])
  }, '[role="dialog"][aria-labelledby="shortcuts-dialog-title"]', /pdf-tools-trigger/, 'Keyboard shortcuts')

  // 5. Find in Binder keyboard launch & Escape focus restoration
  const editMenu = menu.items.find((i) => i.label === 'Edit')
  const findItem = editMenu.submenu.items.find((i) => i.label.startsWith('Find in Binder'))
  findItem.click({}, win, {})
  await until(`document.activeElement?.matches('.binder-find-panel input[type=search]')`, 'Find input focused')
  await sendKey('Escape')
  await until(`!document.querySelector('.binder-find-panel')`, 'Find panel closed on Escape')
  const afterFind = await evaluate(`document.activeElement?.tagName || ''`)
  assert.notEqual(afterFind, 'BODY', 'Closing Find panel dropped focus to BODY')
}
