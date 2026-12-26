import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import {
  appendFileSync,
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync
} from 'node:fs'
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
//
// Virtual capture is also exercised here through the production handler with
// synthetic PDFs and synthetic engine reports: honest vectorMode and wording,
// verification of the staged bytes before anything is published, and
// no-overwrite publication (existing files, links, and a destination that
// appears while verification runs), page-coverage guards (a page with an image
// and a page number is not proof of no images; repeated, out-of-range or
// non-integer page numbers never prove coverage), and the preflight source
// digest check (a changed prepared PDF is refused before anything is written).
// The platform is pinned to linux so the
// system PDF filter (cupsfilter) never runs and the output bytes are exact.
// No window, dialog, printer, shell or network is touched.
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

const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex')
const EXPORT_BYTES = Buffer.from('%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n')
const SENTINEL = Buffer.from('%PDF-1.4\n% existing user PDF, must never change\n%%EOF\n')
const STAGE_MARKER = '.ledgerpdf-edit-copy-'

/** What is at the path without following a link, or null. */
function lstatOrNull(file) {
  try {
    return lstatSync(file)
  } catch (err) {
    if (err.code === 'ENOENT') return null
    throw err
  }
}

function snapshotFile(file) {
  const st = lstatSync(file)
  return { bytes: readFileSync(file), ino: st.ino, size: st.size, mtimeMs: st.mtimeMs }
}

function assertUnchanged(file, before, label) {
  const st = lstatSync(file)
  assert.ok(readFileSync(file).equals(before.bytes), `${label}: bytes changed`)
  assert.equal(st.ino, before.ino, `${label}: file was replaced`)
  assert.equal(st.mtimeMs, before.mtimeMs, `${label}: file was modified`)
}

// Only the Windows host may lack the file-symlink privilege. The simulated
// print platform must not decide which filesystem fixtures can run.
function canCreateFileSymlinks(hostPlatform) {
  if (hostPlatform !== 'win32') return true
  const target = path.join(workDir, 'probe.pdf')
  writeFileSync(target, SENTINEL)
  try {
    symlinkSync(target, path.join(workDir, 'probe-link.pdf'), 'file')
    return true
  } catch (err) {
    if (err.code !== 'EPERM' || err.syscall !== 'symlink') throw err
    console.warn('SKIP: Windows denied file symlink creation. Skipping only linked source, existing links and arriving links.')
    return false
  }
}

async function main() {
  const beforeTempDirs = new Set(listPrintTempDirs())
  const printMod = loadPrintModule()
  let failExport = false
  let failVerify = false
  // Synthetic engine state for virtual capture.
  let exportPages = 1
  let verifyHook = null
  const verifiedPaths = []
  // Where the most recent synthetic export put the prepared PDF (the preflight source).
  let lastExportPath = null
  let checks = 6
  const platformDescriptor = Object.getOwnPropertyDescriptor(process, 'platform')
  const fileSymlinks = canCreateFileSymlinks(platformDescriptor.value)
  Object.defineProperty(process, 'platform', { value: 'linux', configurable: true })

  const defaultReport = (file, pages) => ({
    spool_sha256: sha256(readFileSync(file)),
    pageCount: pages,
    vectorPages: Array.from({ length: pages }, (_, i) => i + 1),
    rasterWrappedPages: [],
    isVectorPreserved: true
  })
  const runEngine = async (cmd) => {
    if (cmd.cmd === 'export') {
      if (failExport) return { ok: false, error: 'Simulated export failure.' }
      mkdirSync(path.dirname(cmd.binder.output), { recursive: true })
      writeFileSync(cmd.binder.output, EXPORT_BYTES)
      lastExportPath = cmd.binder.output
      return { ok: true, result: { pages: exportPages } }
    }
    if (cmd.cmd === 'print_preflight') {
      // The real engine reports the digest of the exact file it read.
      return { ok: true, result: { ...fakePreflight, source_sha256: sha256(readFileSync(cmd.path)) } }
    }
    if (cmd.cmd === 'verify_vector_spool') {
      verifiedPaths.push(cmd.path)
      if (failVerify) return { ok: false, error: 'Simulated spool verify failure.' }
      const report = defaultReport(cmd.path, exportPages)
      // The hook may change the staged file or the destination, and may return a different report.
      const replaced = verifyHook ? verifyHook(cmd.path, report) : undefined
      return { ok: true, result: replaced === undefined ? report : replaced }
    }
    throw new Error(`Unexpected command ${cmd.cmd}`)
  }

  printMod.registerPrintIpc({
    assertTrusted: () => undefined,
    assertSourcesAllowed: () => undefined,
    hiddenDevTest: true,
    runEngine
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
    assert.ok(readFileSync(outPdf).equals(EXPORT_BYTES), 'the saved file holds the exact prepared bytes')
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
  assert.equal(rFail.vectorMode, false, 'a failed capture never claims vector output')
  assert.equal(existsSync(outFail), false, 'a failed verification leaves no output')
  assert.equal(printMod.pendingPrintSpoolCount(), 0)

  // 6. Headless refusal never rasterizes (no page_export) and never reaches a print window.
  assert.equal(pageExportCalls.length, 0)
  assert.equal(createdWindows.length, 0)
  assert.equal(printCalls.length, 0)

  // ------------------------------------------------------------------ virtual capture honesty and publication
  // Helpers shared by the scenarios below. Each case gets its own folder so a stray
  // staging folder, partial file or replaced neighbour is visible in the listing.
  let caseNumber = 0
  const newCase = (name) => {
    const dir = path.join(workDir, `case-${++caseNumber}-${name}`)
    mkdirSync(dir, { recursive: true })
    return dir
  }
  const listing = (dir) => readdirSync(dir).sort()
  const capture = async ({ event = ev, pages = 1, dpi = 300, out, hook = null, request = {}, afterPrepare = null }) => {
    exportPages = pages
    verifyHook = hook
    verifiedPaths.length = 0
    try {
      const prepared = await prepare(event, { sources: {} })
      // Runs between preflight and the save, so it can change the prepared PDF the way a local process could.
      try {
        if (afterPrepare) await afterPrepare(lastExportPath)
      } catch (error) {
        // Fixture setup failed before execute could take ownership of this spool.
        await execute(event, { spoolId: prepared.spoolId, action: 'cancel' })
        throw error
      }
      return await execute(event, {
        spoolId: prepared.spoolId,
        action: 'virtual_capture',
        dpi,
        ...(out === undefined ? {} : { captureOutput: out }),
        ...request
      })
    } finally {
      exportPages = 1
      verifyHook = null
    }
  }
  const assertRefused = (r, label) => {
    assert.equal(r.outcome, 'failed', label)
    assert.equal(r.printed, false, label)
    assert.equal(r.viewerHandoff, false, label)
    assert.equal(r.vectorMode, false, `${label}: a failed capture never claims vector output`)
    assert.equal(r.virtualCapture, undefined, `${label}: no saved-file claim`)
    assert.equal(r.spoolVerification, undefined, `${label}: no verification claim`)
    assert.equal(r.cleanedUp, true, label)
    assert.match(r.reason, /nothing was saved/i, label)
    assert.equal(printMod.pendingPrintSpoolCount(), 0, label)
  }
  const assertSaved = (r, out, label) => {
    assert.equal(r.outcome, 'virtual_captured', label)
    assert.equal(r.printed, false, label)
    assert.equal(r.viewerHandoff, false, label)
    assert.equal(r.cleanedUp, true, label)
    assert.equal(r.virtualCapture.spoolPath, out, label)
    assert.ok(readFileSync(out).equals(EXPORT_BYTES), `${label}: exact bytes at the success target`)
    assert.equal(r.virtualCapture.bytes, EXPORT_BYTES.length, label)
    assert.equal(r.virtualCapture.mode, 'vector_pdf_passthrough', label)
    assert.equal(printMod.pendingPrintSpoolCount(), 0, label)
  }

  // 7. Positive vector report: saved, verified from the staged bytes, vectorMode true, DPI worded as a request.
  {
    const dir = newCase('vector')
    const out = path.join(dir, 'vector-600.pdf')
    let existedWhileVerifying = true
    const r = await capture({
      out,
      dpi: 600,
      hook: () => {
        existedWhileVerifying = lstatOrNull(out) !== null
      }
    })
    assertSaved(r, out, 'positive vector')
    assert.equal(r.vectorMode, true)
    assert.equal(r.spoolVerification.isVectorPreserved, true)
    assert.equal(r.spoolVerification.spool_sha256, sha256(EXPORT_BYTES))
    assert.equal(existedWhileVerifying, false, 'nothing is written to the destination before verification')
    assert.equal(verifiedPaths.length, 1)
    assert.ok(verifiedPaths[0].includes(STAGE_MARKER) && verifiedPaths[0] !== out, 'the staged copy is what is verified')
    assert.equal(r.virtualCapture.dpi, 600, 'dpi is the requested value')
    assert.match(r.reason, /600 DPI was requested/)
    assert.match(r.reason, /not measured/)
    assert.match(r.reason, /unchanged copy/)
    assert.doesNotMatch(r.reason, /NOT verified/)
    assert.doesNotMatch(r.reason, /Captured \d+ DPI/, 'no measured-resolution claim')
    assert.deepEqual(listing(dir), ['vector-600.pdf'], 'staging folder removed')
    checks += 1
  }

  // 8. Mixed, scanned and otherwise unverified reports: saved and useful, never described as all vector.
  {
    const mixed = [
      {
        name: 'mixed',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1], rasterWrappedPages: [2], isVectorPreserved: false }),
        reason: /NOT verified as all vector.*page\(s\) 2 are scanned images.*1 of 2/
      },
      {
        name: 'image-only',
        pages: 1,
        report: (r) => ({ ...r, vectorPages: [], rasterWrappedPages: [1], isVectorPreserved: false }),
        reason: /NOT verified as all vector.*page\(s\) 1 are scanned images.*0 of 1/
      },
      {
        name: 'no-content-page',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1], rasterWrappedPages: [], isVectorPreserved: false }),
        reason: /NOT verified as all vector.*1 page\(s\) have no vector text or paths/
      },
      {
        name: 'contradictory-flag',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1], rasterWrappedPages: [2], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*page\(s\) 2 are scanned images/
      },
      {
        name: 'hybrid-page',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1], hybridPages: [2], isVectorPreserved: false }),
        reason: /NOT verified as all vector.*page\(s\) 2 combine vector content with images.*1 of 2/
      },
      {
        name: 'unknown-page',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1], unknownPages: [2], isVectorPreserved: false }),
        reason: /NOT verified as all vector.*page\(s\) 2 could not be confirmed as vector or image content.*1 of 2/
      },
      {
        name: 'unknown-page-with-true-flag',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1, 2], unknownPages: [2], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*page\(s\) 2 could not be confirmed/
      }
    ]
    for (const m of mixed) {
      const dir = newCase(m.name)
      const out = path.join(dir, `${m.name}.pdf`)
      const r = await capture({ out, pages: m.pages, hook: (_file, report) => m.report(report) })
      assertSaved(r, out, m.name)
      assert.equal(r.vectorMode, false, `${m.name}: never claims all vector`)
      assert.match(r.reason, m.reason, m.name)
      assert.match(r.reason, /300 DPI was requested/, m.name)
      assert.doesNotMatch(r.reason, /Verification found vector text or paths on all/, m.name)
      assert.deepEqual(listing(dir), [`${m.name}.pdf`], m.name)
      checks += 1
    }
  }

  // 9. Negative verification (wrong digest, wrong page count, incomplete or failed report, staged bytes
  //    changed while verifying): nothing is published, an existing neighbour is untouched.
  {
    const negatives = [
      { name: 'wrong-hash', hook: (_f, r) => ({ ...r, spool_sha256: '1'.repeat(64) }) },
      { name: 'wrong-count', hook: (_f, r) => ({ ...r, pageCount: 5 }) },
      { name: 'incomplete-report', hook: () => ({ vectorReady: true, pageCount: 1 }) },
      { name: 'null-report', hook: () => null },
      { name: 'malformed-hybrid-list', hook: (_f, r) => ({ ...r, hybridPages: '1' }) },
      { name: 'malformed-unknown-list', hook: (_f, r) => ({ ...r, unknownPages: { 0: 1 } }) },
      {
        name: 'staged-bytes-changed',
        hook: (file) => {
          appendFileSync(file, '\n% changed after hashing')
        }
      }
    ]
    for (const n of negatives) {
      const dir = newCase(n.name)
      const neighbour = path.join(dir, 'neighbour.pdf')
      writeFileSync(neighbour, SENTINEL)
      const before = snapshotFile(neighbour)
      const out = path.join(dir, `${n.name}.pdf`)
      const r = await capture({ out, hook: n.hook })
      assertRefused(r, n.name)
      assert.equal(lstatOrNull(out), null, `${n.name}: no output`)
      assert.deepEqual(listing(dir), ['neighbour.pdf'], `${n.name}: no staging folder or partial file left`)
      assertUnchanged(neighbour, before, n.name)
      checks += 1
    }
    // The engine itself failing is covered by check 5; confirm the same no-output rule for a missing folder.
    const missing = path.join(workDir, 'no-such-folder', 'out.pdf')
    assertRefused(await capture({ out: missing }), 'missing destination folder')
    assert.equal(lstatOrNull(path.dirname(missing)), null)
    checks += 1
  }

  // 9b. The engine only detects some text or paths on a page; it does not prove a page has no images.
  //     A full-page image with a tiny page number is reported as vector on that page, so the wording must
  //     say images may still be present. Page lists that repeat, fall out of range or are not whole numbers
  //     can never prove coverage, even when the list length equals the page count.
  {
    const dir = newCase('image-with-page-number')
    const out = path.join(dir, 'image-with-page-number.pdf')
    const imagePage = {
      pageNumber: 1,
      imageCount: 1,
      hasTextOps: true,
      hasPathOps: false
    }
    const r = await capture({
      out,
      hook: (_file, report) => ({ ...report, vectorPages: [1], rasterWrappedPages: [], isVectorPreserved: true, pages: [imagePage] })
    })
    assertSaved(r, out, 'image with page number')
    assert.equal(r.vectorMode, true, 'verified vector text or paths on every page keeps the contract')
    assert.match(r.reason, /detected some vector text or paths on each of the 1 page/)
    assert.match(r.reason, /images may still be present/)
    assert.match(r.reason, /counted 1 image\(s\)/, 'the image count comes from the report')
    assert.doesNotMatch(r.reason, /all vector|entirely vector|fully vector|only vector/i, 'no absolute vector claim')
    assert.doesNotMatch(r.reason, /NOT verified/)
    assert.match(r.reason, /300 DPI was requested/)
    assert.deepEqual(listing(dir), ['image-with-page-number.pdf'])
    checks += 1

    const unusableCounts = [
      { name: 'no-image-count', pages: undefined },
      { name: 'bad-image-count', pages: [{ ...imagePage, imageCount: 1.5 }] }
    ]
    for (const u of unusableCounts) {
      const dirU = newCase(u.name)
      const outU = path.join(dirU, `${u.name}.pdf`)
      const rU = await capture({
        out: outU,
        hook: (_f, report) => ({ ...report, ...(u.pages ? { pages: u.pages } : {}) })
      })
      assertSaved(rU, outU, u.name)
      assert.equal(rU.vectorMode, true, u.name)
      assert.match(rU.reason, /images may still be present/, u.name)
      assert.match(rU.reason, /no image count/, `${u.name}: an unusable count is never turned into a figure`)
      assert.doesNotMatch(rU.reason, /counted \d/, u.name)
      checks += 1
    }
  }

  {
    const badCoverage = [
      {
        name: 'duplicate-page',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1, 1], rasterWrappedPages: [], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*1 page\(s\) have no vector text or paths; the report listed a page number that is repeated, out of range or not a whole number.*1 of 2/
      },
      {
        name: 'out-of-range-high',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1, 3], rasterWrappedPages: [], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*1 page\(s\) have no vector text or paths; the report listed a page number that is repeated, out of range or not a whole number.*1 of 2/
      },
      {
        name: 'out-of-range-zero',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [0, 1], rasterWrappedPages: [], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*1 page\(s\) have no vector text or paths; the report listed a page number that is repeated, out of range or not a whole number/
      },
      {
        name: 'negative-page',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [-1, 2], rasterWrappedPages: [], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*1 page\(s\) have no vector text or paths; the report listed a page number that is repeated/
      },
      {
        name: 'fractional-page',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1, 1.5], rasterWrappedPages: [], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*1 page\(s\) have no vector text or paths; the report listed a page number that is repeated/
      },
      {
        name: 'text-page',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1, '2'], rasterWrappedPages: [], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*1 page\(s\) have no vector text or paths; the report listed a page number that is repeated/
      },
      {
        name: 'nan-page',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1, Number.NaN], rasterWrappedPages: [], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*1 page\(s\) have no vector text or paths; the report listed a page number that is repeated/
      },
      {
        name: 'extra-valid-page',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1, 2, 2], rasterWrappedPages: [], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*the report listed a page number that is repeated.*2 of 2/
      },
      {
        name: 'invalid-scanned-entry',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1, 2], rasterWrappedPages: [7], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*the report listed a page number that is repeated.*2 of 2/
      },
      {
        name: 'repeated-unknown-entry',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1], unknownPages: [2, 2], isVectorPreserved: false }),
        reason: /NOT verified as all vector.*page\(s\) 2 could not be confirmed.*the report listed a page number that is repeated/
      },
      {
        name: 'repeated-scanned-entry',
        pages: 2,
        report: (r) => ({ ...r, vectorPages: [1], rasterWrappedPages: [2, 2], isVectorPreserved: true }),
        reason: /NOT verified as all vector.*page\(s\) 2 are scanned images.*the report listed a page number that is repeated/
      }
    ]
    for (const b of badCoverage) {
      const dir = newCase(b.name)
      const out = path.join(dir, `${b.name}.pdf`)
      const r = await capture({ out, pages: b.pages, hook: (_file, report) => b.report(report) })
      assertSaved(r, out, b.name)
      assert.equal(r.vectorMode, false, `${b.name}: a malformed page list never proves coverage`)
      assert.match(r.reason, b.reason, b.name)
      assert.doesNotMatch(r.reason, /detected some vector text or paths on each/, b.name)
      assert.match(r.reason, /300 DPI was requested/, b.name)
      assert.deepEqual(listing(dir), [`${b.name}.pdf`], b.name)
      checks += 1
    }
  }

  // 9c. The prepared PDF must still be the exact preflight PDF. A changed, replaced, missing or linked
  //     source is refused before anything is generated, verified or written. No recipient file appears,
  //     the engine never sees the changed content, an existing neighbour is untouched, and every
  //     temporary folder is removed. A swap after the digest check cannot change the saved bytes.
  {
    const srcStages = () => readdirSync(tmpdir()).filter((n) => n.startsWith('ledgerpdf-print-src-'))
    assert.deepEqual(srcStages(), [], 'no private source stage exists before these cases')
    const mutations = [
      { name: 'source-appended', mutate: (file) => appendFileSync(file, '\n% appended after preflight') },
      {
        name: 'source-same-length',
        mutate: (file) => {
          const changed = Buffer.from(EXPORT_BYTES)
          changed[changed.length - 2] ^= 0x01
          assert.equal(changed.length, EXPORT_BYTES.length)
          assert.ok(!changed.equals(EXPORT_BYTES))
          writeFileSync(file, changed)
        }
      },
      { name: 'source-replaced', mutate: (file) => writeFileSync(file, SENTINEL) },
      { name: 'source-emptied', mutate: (file) => writeFileSync(file, Buffer.alloc(0)) },
      { name: 'source-deleted', mutate: (file) => rmSync(file, { force: true }) }
    ]
    if (fileSymlinks) {
      mutations.push({
        name: 'source-linked',
        // The link target holds the exact preflight bytes, so only refusing the link itself stops it.
        mutate: (file) => {
          const copy = `${file}.copy`
          writeFileSync(copy, EXPORT_BYTES)
          rmSync(file, { force: true })
          symlinkSync(copy, file)
        }
      })
    }
    for (const m of mutations) {
      const dir = newCase(m.name)
      const neighbour = path.join(dir, 'neighbour.pdf')
      writeFileSync(neighbour, SENTINEL)
      const before = snapshotFile(neighbour)
      const out = path.join(dir, `${m.name}.pdf`)
      const r = await capture({ out, afterPrepare: m.mutate })
      assertRefused(r, m.name)
      assert.match(r.reason, /changed after preflight/, m.name)
      assert.equal(lstatOrNull(out), null, `${m.name}: no recipient file`)
      assert.equal(verifiedPaths.length, 0, `${m.name}: the engine never saw the changed content`)
      assert.deepEqual(listing(dir), ['neighbour.pdf'], `${m.name}: no staging folder or partial file left`)
      assertUnchanged(neighbour, before, m.name)
      assert.deepEqual(srcStages(), [], `${m.name}: no private source stage left`)
      checks += 1
    }

    // The source changing after the digest check (here while the staged copy is verified) cannot change
    // what was saved: the saved bytes are the checked ones and they are verified on their own.
    const dirSwap = newCase('swap-after-check')
    const outSwap = path.join(dirSwap, 'swap-after-check.pdf')
    let stagesDuringVerify = null
    const rSwap = await capture({
      out: outSwap,
      hook: () => {
        stagesDuringVerify = srcStages()
        writeFileSync(lastExportPath, SENTINEL)
      }
    })
    assertSaved(rSwap, outSwap, 'swap after check')
    assert.deepEqual(stagesDuringVerify, [], 'the private source stage is gone before the staged copy is verified')
    assert.equal(rSwap.spoolVerification.spool_sha256, sha256(EXPORT_BYTES))
    assert.deepEqual(listing(dirSwap), ['swap-after-check.pdf'])
    assert.deepEqual(srcStages(), [])
    checks += 1

    // An untouched source still saves normally and leaves nothing behind.
    const dirOk = newCase('source-intact')
    const outOk = path.join(dirOk, 'source-intact.pdf')
    const rOk = await capture({ out: outOk })
    assertSaved(rOk, outOk, 'intact source')
    assert.equal(rOk.vectorMode, true)
    assert.deepEqual(srcStages(), [])
    checks += 1
  }

  // 10. Cancellation: scripted and dialog-less paths claim nothing and write nothing.
  {
    const rCancelAction = await (async () => {
      const prepared = await prepare(ev, { sources: {} })
      return execute(ev, { spoolId: prepared.spoolId, action: 'cancel' })
    })()
    assert.equal(rCancelAction.outcome, 'cancelled')
    assert.equal(rCancelAction.vectorMode, false, 'a cancelled print never claims vector output')

    const previous = process.env.WPT_DEV_PRINT_CAPTURE_SEQUENCE
    process.env.WPT_DEV_PRINT_CAPTURE_SEQUENCE = JSON.stringify([null])
    let rScripted
    try {
      rScripted = await capture({})
    } finally {
      if (previous === undefined) delete process.env.WPT_DEV_PRINT_CAPTURE_SEQUENCE
      else process.env.WPT_DEV_PRINT_CAPTURE_SEQUENCE = previous
    }
    assert.equal(rScripted.outcome, 'cancelled')
    assert.equal(rScripted.vectorMode, false)
    assert.equal(rScripted.virtualCapture, undefined)
    assert.equal(rScripted.spoolVerification, undefined)
    assert.equal(rScripted.cleanedUp, true)
    assert.equal(verifiedPaths.length, 0, 'nothing is verified or generated after a cancel')

    const rNoDialog = await capture({})
    assert.equal(rNoDialog.outcome, 'failed')
    assert.equal(rNoDialog.vectorMode, false)
    assert.equal(rNoDialog.virtualCapture, undefined)
    assert.equal(rNoDialog.cleanedUp, true)
    assert.equal(printMod.pendingPrintSpoolCount(), 0)
    checks += 1
  }

  // Second registration: a save dialog, an output approval and a spy in place of the OS print boundary.
  // Registering again replaces the handlers; spool state is shared in the loaded module.
  let allowOutput = true
  const approvedOutputs = []
  let dialogAnswer = { canceled: true }
  const dialogCalls = []
  const printBoundary = { available: 0, printed: 0 }
  printMod.registerPrintIpc({
    assertTrusted: () => undefined,
    assertSourcesAllowed: () => undefined,
    hiddenDevTest: false,
    runEngine,
    systemPrint: {
      id: 'spy',
      isAvailable: () => {
        printBoundary.available += 1
        return { available: false, reason: 'Spy boundary: not available.' }
      },
      print: async () => {
        printBoundary.printed += 1
        throw new Error('Virtual capture must never reach the system print boundary.')
      }
    },
    dialog: {
      showSaveDialog: async (options) => {
        dialogCalls.push(options)
        return dialogAnswer
      }
    },
    authorizeOutput: (p) => {
      approvedOutputs.push(p)
      if (!allowOutput) throw new Error('That output file was not approved.')
    }
  })
  const prepare2 = handlers.get('print:preflight_prepare')
  const execute2 = handlers.get('print:execute')
  const capture2 = async ({ event = ev, pages = 1, dpi = 300, out, hook = null }) => {
    exportPages = pages
    verifyHook = hook
    verifiedPaths.length = 0
    try {
      const prepared = await prepare2(event, { sources: {} })
      const spoolId = prepared.spoolId
      return {
        spoolId,
        result: await execute2(event, {
          spoolId,
          action: 'virtual_capture',
          dpi,
          ...(out === undefined ? {} : { captureOutput: out })
        })
      }
    } finally {
      exportPages = 1
      verifyHook = null
    }
  }

  // 11. Existing destination (a file, an input PDF, links): refused, the existing entry is unchanged.
  {
    const dir = newCase('existing')
    const existing = path.join(dir, 'existing.pdf')
    const input = path.join(dir, 'input.pdf')
    writeFileSync(existing, SENTINEL)
    writeFileSync(input, SENTINEL)
    const beforeExisting = snapshotFile(existing)
    const beforeInput = snapshotFile(input)

    const rExisting = (await capture2({ out: existing })).result
    assertRefused(rExisting, 'existing file')
    assert.match(rExisting.reason, /overwrite an existing file/i)
    assertUnchanged(existing, beforeExisting, 'existing file')
    assert.equal(verifiedPaths.length, 0, 'an existing destination is refused before any generation')

    // The input PDF named as the output is just an existing file: refused, untouched.
    assertRefused((await capture2({ out: input })).result, 'input as output')
    assertUnchanged(input, beforeInput, 'input as output')

    if (fileSymlinks) {
      symlinkSync(input, path.join(dir, 'link-to-input.pdf'))
      assertRefused((await capture2({ out: path.join(dir, 'link-to-input.pdf') })).result, 'symlink')
      assert.ok(lstatSync(path.join(dir, 'link-to-input.pdf')).isSymbolicLink(), 'the link is still a link')
      assertUnchanged(input, beforeInput, 'symlink target')

      symlinkSync(path.join(dir, 'never-created.pdf'), path.join(dir, 'dangling.pdf'))
      assertRefused((await capture2({ out: path.join(dir, 'dangling.pdf') })).result, 'dangling symlink')
      assert.equal(lstatOrNull(path.join(dir, 'never-created.pdf')), null, 'a dangling link is not followed')
      assert.ok(lstatSync(path.join(dir, 'dangling.pdf')).isSymbolicLink())
    }
    const expected = ['existing.pdf', 'input.pdf', 'dangling.pdf', 'link-to-input.pdf']
      .filter((n) => lstatOrNull(path.join(dir, n)) !== null)
      .sort()
    assert.deepEqual(listing(dir), expected, 'no staging folder or extra file')
    assert.ok(approvedOutputs.includes(existing), 'the explicit output was sent through approval first')
    checks += 1
  }

  // 12. A destination that appears while verification runs is never replaced (file, input link, dangling link).
  {
    const dir = newCase('arrival')
    const input = path.join(dir, 'input.pdf')
    writeFileSync(input, SENTINEL)
    const beforeInput = snapshotFile(input)

    const arrivals = [
      {
        name: 'file',
        place: (target) => writeFileSync(target, SENTINEL),
        check: (target) => assert.ok(readFileSync(target).equals(SENTINEL))
      },
      {
        name: 'link-to-input',
        requiresSymlink: true,
        place: (target) => symlinkSync(input, target),
        check: (target) => {
          assert.ok(lstatSync(target).isSymbolicLink(), 'the arrived link is still a link')
          assertUnchanged(input, beforeInput, 'arrived link target')
        }
      },
      {
        name: 'dangling-link',
        requiresSymlink: true,
        place: (target) => symlinkSync(path.join(dir, 'arrival-never-created.pdf'), target),
        check: (target) => {
          assert.ok(lstatSync(target).isSymbolicLink(), 'the arrived dangling link is still a link')
          assert.equal(lstatOrNull(path.join(dir, 'arrival-never-created.pdf')), null)
        }
      }
    ]
    for (const a of arrivals) {
      if (!fileSymlinks && a.requiresSymlink) continue
      const out = path.join(dir, `arrives-${a.name}.pdf`)
      let placedAfterCheck = false
      const { result } = await capture2({
        out,
        hook: () => {
          assert.equal(lstatOrNull(out), null, 'absent when verification starts')
          a.place(out)
          placedAfterCheck = lstatOrNull(out) !== null
        }
      })
      assert.ok(placedAfterCheck, `arrival ${a.name}: fixture was placed during verification`)
      assertRefused(result, `arrival ${a.name}`)
      assert.match(result.reason, /overwrite an existing file/i, `arrival ${a.name}`)
      assert.equal(verifiedPaths.length, 1, `arrival ${a.name}: a refused publish is not retried`)
      a.check(out)
      assertUnchanged(input, beforeInput, `arrival ${a.name}`)
      assert.equal(
        readdirSync(dir).some((n) => n.startsWith(STAGE_MARKER)),
        false,
        `arrival ${a.name}: staging folder removed`
      )
      rmSync(out, { force: true })
      checks += 1
    }
    assert.deepEqual(listing(dir), ['input.pdf'])
  }

  // 13. Approvals, ownership and single use are preserved.
  {
    const dir = newCase('ownership')
    const out = path.join(dir, 'owned.pdf')

    // An unapproved output is refused before anything runs, and the print copy stays usable for a retry.
    allowOutput = false
    exportPages = 1
    const prepared = await prepare2(ev, { sources: {} })
    await assert.rejects(
      () => execute2(ev, { spoolId: prepared.spoolId, action: 'virtual_capture', dpi: 300, captureOutput: out }),
      /not approved/
    )
    assert.equal(lstatOrNull(out), null)
    assert.equal(printMod.pendingPrintSpoolCount(), 1, 'the copy is still available after a refused approval')
    allowOutput = true

    // Another window cannot use it.
    await assert.rejects(
      () =>
        execute2(makeFakeEvent(99), {
          spoolId: prepared.spoolId,
          action: 'virtual_capture',
          dpi: 300,
          captureOutput: out
        }),
      /another window/
    )
    assert.equal(lstatOrNull(out), null)

    const rOwner = await execute2(ev, {
      spoolId: prepared.spoolId,
      action: 'virtual_capture',
      dpi: 300,
      captureOutput: out
    })
    assertSaved(rOwner, out, 'owner capture')
    assert.equal(rOwner.vectorMode, true)
    // Single use: the same spool cannot be used again, and the saved file stays as it was.
    const savedBefore = snapshotFile(out)
    await assert.rejects(
      () => execute2(ev, { spoolId: prepared.spoolId, action: 'virtual_capture', dpi: 300, captureOutput: out }),
      /no longer available/
    )
    assertUnchanged(out, savedBefore, 'saved file after reuse attempt')

    // A save dialog result is used as the destination, and a cancelled dialog writes nothing.
    const picked = path.join(dir, 'picked.pdf')
    dialogAnswer = { canceled: false, filePath: picked }
    const viaDialog = (await capture2({})).result
    assertSaved(viaDialog, picked, 'dialog destination')
    assert.equal(dialogCalls.length, 1)
    dialogAnswer = { canceled: true }
    const cancelled = (await capture2({})).result
    assert.equal(cancelled.outcome, 'cancelled')
    assert.equal(cancelled.vectorMode, false)
    assert.equal(cancelled.cleanedUp, true)
    assert.deepEqual(listing(dir), ['owned.pdf', 'picked.pdf'])
    assert.equal(printMod.pendingPrintSpoolCount(), 0)
    checks += 1
  }

  // 14. No physical printing and no print window anywhere in the virtual capture paths.
  assert.equal(printBoundary.available, 0, 'the OS print boundary was never probed')
  assert.equal(printBoundary.printed, 0, 'the OS print boundary was never used')
  assert.equal(printCalls.length, 0)
  assert.equal(createdWindows.length, 0)
  assert.equal(pageExportCalls.length, 0)
  Object.defineProperty(process, 'platform', platformDescriptor)
  checks += 1

  const leaked = listPrintTempDirs().filter((n) => !beforeTempDirs.has(n))
  assert.deepEqual(leaked, [], `Leaked print temp dirs: ${leaked.join(', ')}`)
  console.log(JSON.stringify({ ok: true, checks, fileSymlinks, leakedTempDirs: 0, printWindows: createdWindows.length }))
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
