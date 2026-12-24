/**
 * Real desktop app accessible PDF/UA-1 export verifier (AC-1).
 *
 * Opens a synthetic embedded-font PDF in hidden Electron (`WPT_DEV_SHOW_WINDOW=0`),
 * opens Send-Out Preflight (`ControlOrMeta+e`), verifies tagged export starts
 * unchecked (opt-in, not default), enables tagging with a Document Title, exports
 * through the real app export path (`SendOutPreflight` -> `session.ts` -> main IPC
 * -> `export_binder`), and validates the resulting PDF with `validate_accessible_file`.
 *
 * Under `CI=true` or `WPT_REQUIRE_VERAPDF=1`, missing veraPDF fails the check.
 */
const assert = require('node:assert/strict')
const { spawnSync } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { setTimeout: delay } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')
const electron = require('electron')

function makeEmbeddedPdf(pyBin, engineDir, fontPath, outPath) {
  const code = `
import sys
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

font_path, out_path = sys.argv[1], sys.argv[2]
pdfmetrics.registerFont(TTFont("LibSansExportCheck", font_path))
c = canvas.Canvas(out_path, pagesize=letter, initialFontName="LibSansExportCheck", initialFontSize=11)
c.setTitle("Synthetic Accessible Workpaper")
c.setFont("LibSansExportCheck", 14)
c.drawString(72, 740, "Lead Sheet A-1")
c.setFont("LibSansExportCheck", 11)
c.drawString(72, 712, "Prepared for accessible desktop export verification.")
c.save()
`
  const proc = spawnSync(pyBin, ['-c', code, fontPath, outPath], { cwd: engineDir, encoding: 'utf-8' })
  if (proc.error) throw proc.error
  assert.equal(proc.status, 0, proc.stderr || proc.stdout)
}

function validateExport(pyBin, engineDir, pdfPath) {
  const code = `
import json, os, sys
from workpaper_engine.accessible_export import validate_accessible_file
val = validate_accessible_file({"path": sys.argv[1]})
print(json.dumps(val))
`
  const proc = spawnSync(pyBin, ['-c', code, pdfPath], {
    cwd: engineDir,
    env: { ...process.env, PYTHONPATH: engineDir },
    encoding: 'utf-8'
  })
  if (proc.error) throw proc.error
  assert.equal(proc.status, 0, proc.stderr || proc.stdout)
  return JSON.parse(proc.stdout.trim())
}

if (!process.versions.electron) {
  const appDir = path.resolve(__dirname, '..')
  const repoDir = path.resolve(appDir, '..')
  const engineDir = path.join(repoDir, 'engine')
  const pyBin = path.join(engineDir, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const fontPath = path.join(repoDir, 'tools', 'document-intelligence', 'assets', 'fonts', 'LiberationSans-Regular.ttf')
  const rendererUrl = pathToFileURL(path.join(appDir, 'out/renderer/index.html')).href
  const work = fs.mkdtempSync(path.join(os.tmpdir(), 'lpdf-a11y-export-'))

  try {
    const srcPdf = path.join(work, 'source-embedded.pdf')
    const outPdf = path.join(work, 'exported-accessible.pdf')
    makeEmbeddedPdf(pyBin, engineDir, fontPath, srcPdf)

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
        WPT_DEV_BOOKMARK_INDEX_SAVE: outPdf,
        ELECTRON_RENDERER_URL: rendererUrl
      }
    })
    if (result.error) throw result.error
    assert.equal(result.status, 0, 'verify-desktop-accessible-export Electron run failed')
    assert.equal(fs.existsSync(outPdf), true, 'Expected accessible export PDF was not written')

    const val = validateExport(pyBin, engineDir, outPdf)
    assert.equal(val.structuralValidation?.passed, true, `Structural PDF/UA-1 failed: ${JSON.stringify(val.structuralValidation)}`)

    const required = ['1', 'true'].includes(String(process.env.CI || '').toLowerCase()) ||
      ['1', 'true'].includes(String(process.env.WPT_REQUIRE_VERAPDF || '').toLowerCase())
    const ind = val.independentValidator || {}
    if (required) {
      assert.equal(ind.status, 'RAN', `veraPDF is required in CI (WPT_REQUIRE_VERAPDF=1), got: ${JSON.stringify(ind)}`)
      assert.equal(ind.passed, true, `veraPDF PDF/UA-1 failed: ${JSON.stringify(ind)}`)
      assert.equal(val.verifiedCompliant, true, 'verifiedCompliant must be true when veraPDF passes')
      console.log('verify-desktop-accessible-export: PASS (app export path + structural + veraPDF ua1)')
    } else if (ind.status === 'RAN') {
      assert.equal(ind.passed, true, `veraPDF PDF/UA-1 failed: ${JSON.stringify(ind)}`)
      assert.equal(val.verifiedCompliant, true)
      console.log('verify-desktop-accessible-export: PASS (app export path + structural + veraPDF ua1)')
    } else {
      assert.equal(val.verifiedCompliant, false, 'verifiedCompliant must stay false when veraPDF is NOT_RUN')
      console.log('verify-desktop-accessible-export: PASS (app export path + structural; veraPDF NOT_RUN locally)')
    }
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
  const evaluate = (code) => win.webContents.executeJavaScript(code)
  async function until(condition, label, maxTicks = 400) {
    for (let i = 0; i < maxTicks; i++) {
      if (await evaluate(condition)) return
      await delay(50)
    }
    const snippet = await evaluate(`document.body ? document.body.innerText.slice(0, 500) : ''`).catch(() => '')
    throw new Error(`Timed out waiting for: ${label}\nPage text: ${snippet}`)
  }

  await until(`document.querySelectorAll('.page-slot').length === 1`, 'embedded PDF loaded')

  // Open Send-Out Preflight via the same shortcut a user uses
  const dbg = win.webContents.debugger
  dbg.attach('1.3')
  try {
    const modMask = process.platform === 'darwin' ? 4 : 2
    await dbg.sendCommand('Input.dispatchKeyEvent', {
      type: 'rawKeyDown', key: 'e', code: 'KeyE', windowsVirtualKeyCode: 69, nativeVirtualKeyCode: 69, modifiers: modMask
    })
    await dbg.sendCommand('Input.dispatchKeyEvent', {
      type: 'keyUp', key: 'e', code: 'KeyE', windowsVirtualKeyCode: 69, nativeVirtualKeyCode: 69, modifiers: modMask
    })
  } finally {
    try { dbg.detach() } catch { /* ignore */ }
  }

  await until(`!!document.querySelector('.preflight-accessible input[type="checkbox"]')`, 'Send-out preflight accessible checkbox')
  const startsChecked = await evaluate(`document.querySelector('.preflight-accessible input[type="checkbox"]').checked`)
  assert.equal(startsChecked, false, 'Tagged accessible export MUST remain opt-in (unchecked by default)')

  await evaluate(`document.querySelector('.preflight-accessible input[type="checkbox"]').click()`)
  await until(`!!document.querySelector('.preflight-accessible input[type="text"]')`, 'Document title input revealed')
  await evaluate(`(() => {
    const inp = document.querySelector('.preflight-accessible input[type="text"]');
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    setter.call(inp, 'Desktop App Accessible Export Check');
    inp.dispatchEvent(new Event('input', { bubbles: true }));
    inp.dispatchEvent(new Event('change', { bubbles: true }));
  })()`)

  // Trigger real export through SendOutPreflight footer button
  await evaluate(`(() => {
    const btns = Array.from(document.querySelectorAll('.preflight-actions button'));
    const cont = btns.find(b => b.textContent.trim() === 'Continue to save');
    const anyway = btns.find(b => b.textContent.includes('Send anyway'));
    if (cont) cont.click();
    else if (anyway) anyway.click();
    else throw new Error('No export action button found');
  })()`)
  // Handle two-step "Send anyway" if any attention finding exists
  await delay(150)
  const armed = await evaluate(`(() => {
    const btn = Array.from(document.querySelectorAll('.preflight-actions button')).find(b => b.textContent.includes('choose file'));
    if (btn) { btn.click(); return true; }
    return false;
  })()`)
  if (armed) await delay(100)

  const outPdf = process.env.WPT_DEV_BOOKMARK_INDEX_SAVE
  await until(
    `!document.querySelector('[role="dialog"][aria-label="Send-out readiness"]')`,
    'Send-out preflight closed after export'
  )
  // Wait for the engine to finish writing the PDF to disk
  for (let i = 0; i < 400; i++) {
    if (fs.existsSync(outPdf) && fs.statSync(outPdf).size > 0) return
    await delay(50)
  }
  const status = await evaluate(`document.body.innerText.slice(0, 600)`).catch(() => '')
  throw new Error(`Exported PDF not written at ${outPdf}\nPage text: ${status}`)
}
