import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import Module, { createRequire } from 'node:module'

const require = createRequire(import.meta.url)
const esbuild = require('esbuild')

// Bundle app/src/main/print.ts in memory with a strict mock Electron module so
// we verify DP-02 IPC semantics (cancel, error, virtual capture, headless
// print refusal and temp-dir cleanup). The interactive vector print boundary
// (verified spool bytes, geometry, cancel, refusal, failure cleanup) is covered
// by verify-print-system.mjs.
const root = path.resolve(import.meta.dirname, '..')
const printTsPath = path.join(root, 'src', 'main', 'print.ts')
const workDir = mkdtempSync(path.join(tmpdir(), 'lpdf-verify-print-ipc-'))

const handlers = new Map()
const printCalls = []
const createdWindows = []
const pageExportCalls = []
let nextPrintResult = { success: true, failureReason: '' }
const appListeners = new Map()
class FakeBrowserWindow {
  constructor(opts) {
    this.opts = opts
    this._destroyed = false
    this.loadedUrl = null
    createdWindows.push(this)
    this.webContents = {
      print: (printOpts, cb) => {
        printCalls.push({ url: this.loadedUrl, options: printOpts, webPreferences: this.opts?.webPreferences })
        cb(nextPrintResult.success, nextPrintResult.failureReason)
      }
    }
  }
  async loadURL(url) {
    this.loadedUrl = url
  }
  isDestroyed() {
    return this._destroyed
  }
  destroy() {
    this._destroyed = true
  }
}
const fakeElectron = {
  BrowserWindow: FakeBrowserWindow,
  app: {
    on(event, fn) {
      if (!appListeners.has(event)) appListeners.set(event, [])
      appListeners.get(event).push(fn)
    }
  },
  ipcMain: {
    handle(channel, fn) {
      handlers.set(channel, fn)
    }
  }
}

const origLoad = Module._load
Module._load = function patched(request, parent, isMain) {
  if (request === 'electron') return fakeElectron
  return origLoad.call(this, request, parent, isMain)
}

function loadPrintModule() {
  // print.ts imports ./print-system, so bundle (electron stays external and is mocked).
  const built = esbuild.buildSync({
    entryPoints: [printTsPath],
    bundle: true,
    write: false,
    format: 'cjs',
    platform: 'node',
    target: 'node20',
    external: ['electron'],
    logLevel: 'silent'
  })
  const code = built.outputFiles[0].text
  const mod = new Module(printTsPath)
  mod.filename = printTsPath
  mod.paths = Module._nodeModulePaths(path.dirname(printTsPath))
  mod._compile(code, printTsPath)
  return mod.exports
}

function listPrintTempDirs() {
  return readdirSync(tmpdir()).filter((n) => n.startsWith('ledgerpdf-print-'))
}

function makeFakeEvent(senderId = 1) {
  const listeners = new Map()
  return {
    sender: {
      id: senderId,
      once(ev, fn) {
        listeners.set(ev, fn)
      },
      emit(ev) {
        const fn = listeners.get(ev)
        if (fn) fn()
      }
    }
  }
}

const fakePreflight = {
  source_sha256: '0'.repeat(64),
  pageCount: 1,
  mixedPageSizes: false,
  distinctSizesPt: [[612, 792]],
  colorSpaces: ['/DeviceRGB'],
  outputIntents: [],
  totalFonts: 1,
  unembeddedFonts: 0,
  errorCount: 0,
  warningCount: 0,
  vectorReady: true,
  pages: [],
  findings: []
}

async function main() {
  const beforeTempDirs = new Set(listPrintTempDirs())
  const printMod = loadPrintModule()
  let failExport = false
  let failVerify = false

  printMod.registerPrintIpc({
    assertTrusted: () => undefined,
    assertSourcesAllowed: () => undefined,
    hiddenDevTest: true,
    runEngine: async (cmd) => {
      if (cmd.cmd === 'export') {
        if (failExport) return { ok: false, error: 'Simulated export failure.' }
        mkdirSync(path.dirname(cmd.binder.output), { recursive: true })
        writeFileSync(cmd.binder.output, '%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n')
        return { ok: true, result: { pages: 1 } }
      }
      if (cmd.cmd === 'print_preflight') {
        return { ok: true, result: fakePreflight }
      }
      if (cmd.cmd === 'verify_vector_spool') {
        if (failVerify) return { ok: false, error: 'Simulated spool verify failure.' }
        return { ok: true, result: { vectorReady: true, pageCount: 1 } }
      }
      throw new Error(`Unexpected command ${cmd.cmd}`)
    }
  })

  const prepare = handlers.get('print:preflight_prepare')
  const execute = handlers.get('print:execute')
  const ev = makeFakeEvent(42)

  // 1. Prepare -> cancel cleans temp dir immediately, never opens print dialog
  const p1 = await prepare(ev, { sources: {} })
  assert.equal(printMod.pendingPrintSpoolCount(), 1)
  assert.equal(p1.preflight.vectorReady, true)
  const r1 = await execute(ev, { spoolId: p1.spoolId, action: 'cancel' })
  assert.equal(r1.outcome, 'cancelled')
  assert.equal(r1.printed, false)
  assert.equal(r1.viewerHandoff, false)
  assert.equal(r1.cleanedUp, true)
  assert.equal(printMod.pendingPrintSpoolCount(), 0)
  assert.equal(printCalls.length, 0)

  // 2. Headless system_viewer / system_print request is refused and cleaned up
  const p2 = await prepare(ev, { sources: {} })
  const r2 = await execute(ev, { spoolId: p2.spoolId, action: 'system_viewer' })
  assert.equal(r2.outcome, 'failed')
  assert.equal(r2.printed, false)
  assert.equal(r2.viewerHandoff, false)
  assert.equal(r2.cleanedUp, true)
  assert.equal(printCalls.length, 0)
  assert.equal(printMod.pendingPrintSpoolCount(), 0)

  // 3. Export failure cleans up temp dir immediately
  failExport = true
  await assert.rejects(() => prepare(ev, { sources: {} }), /Simulated export failure/)
  failExport = false
  assert.equal(printMod.pendingPrintSpoolCount(), 0)

  // 4. Virtual capture at 300 & 600 DPI succeeds and cleans up temp dir
  for (const dpi of [300, 600]) {
    const outPdf = path.join(workDir, `spool-${dpi}.pdf`)
    const p = await prepare(ev, { sources: {} })
    const r = await execute(ev, { spoolId: p.spoolId, action: 'virtual_capture', dpi, captureOutput: outPdf })
    assert.equal(r.outcome, 'virtual_captured')
    assert.equal(r.printed, false)
    assert.equal(r.viewerHandoff, false)
    assert.equal(r.cleanedUp, true)
    assert.equal(existsSync(outPdf), true)
    assert.equal(printMod.pendingPrintSpoolCount(), 0)
  }

  // 5. Verification failure during virtual_capture still cleans up temp dir
  failVerify = true
  const outFail = path.join(workDir, 'spool-fail.pdf')
  const pFail = await prepare(ev, { sources: {} })
  const rFail = await execute(ev, { spoolId: pFail.spoolId, action: 'virtual_capture', dpi: 300, captureOutput: outFail })
  failVerify = false
  assert.equal(rFail.outcome, 'failed')
  assert.equal(rFail.printed, false)
  assert.equal(rFail.cleanedUp, true)
  assert.equal(printMod.pendingPrintSpoolCount(), 0)

  // 6. Headless refusal never rasterizes (no page_export) and never reaches a print window.
  assert.equal(pageExportCalls.length, 0)
  assert.equal(createdWindows.length, 0)
  assert.equal(printCalls.length, 0)

  const leaked = listPrintTempDirs().filter((n) => !beforeTempDirs.has(n))
  assert.deepEqual(leaked, [], `Leaked print temp dirs: ${leaked.join(', ')}`)
  console.log(JSON.stringify({ ok: true, checks: 6, leakedTempDirs: 0, printWindows: createdWindows.length }))
}

main()
  .catch((err) => {
    console.error(err)
    process.exitCode = 1
  })
  .finally(() => {
    Module._load = origLoad
    rmSync(workDir, { recursive: true, force: true })
  })
