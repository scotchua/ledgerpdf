import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import {
  chmodSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync
} from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import Module, { createRequire } from 'node:module'

// Headless regression for the interactive vector print boundary (CONV-03).
//
// app/src/main/print.ts and print-system.ts are bundled in memory against a
// mock Electron module. The OS print dialog is replaced by a mock adapter that
// CAPTURES THE BYTES it is handed, so we can prove the exact verified spool PDF
// (boxes, rotations, mixed sizes, fonts, line work, annotations) reaches the
// interactive boundary unchanged. The production Electron adapter is exercised
// against fake window and session classes. No window, dialog, printer, shell
// or network is ever touched.
const require = createRequire(import.meta.url)
const esbuild = require('esbuild')

const root = path.resolve(import.meta.dirname, '..')
const printTsPath = path.join(root, 'src', 'main', 'print.ts')
const printSystemTsPath = path.join(root, 'src', 'main', 'print-system.ts')
const quitCleanupTsPath = path.join(root, 'src', 'main', 'quit-cleanup.ts')
const workDir = mkdtempSync(path.join(tmpdir(), 'lpdf-verify-print-system-'))
const tick = () => new Promise((resolve) => setImmediate(resolve))
const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex')

async function waitFor(predicate, label) {
  // Real asynchronous file removal runs on the thread pool, so wait on time, not on loop turns.
  const deadline = Date.now() + 10_000
  while (Date.now() < deadline) {
    if (predicate()) return
    await new Promise((resolve) => setTimeout(resolve, 2))
  }
  throw new Error(`Timed out waiting for ${label}`)
}

// ---------------------------------------------------------------- electron mock

const current = { handlers: new Map(), quit: [] }
const fakeElectron = {
  BrowserWindow: class {
    constructor() {
      throw new Error('A real BrowserWindow must never be constructed by these tests.')
    }
  },
  session: undefined,
  app: {
    // print.ts must register no quit hook of its own: quit cleanup belongs to the
    // one bounded will-quit wait (quit-cleanup.ts). Any registration is recorded and asserted empty.
    on(event, fn) {
      if (event === 'before-quit' || event === 'will-quit') current.quit.push(fn)
    }
  },
  ipcMain: {
    handle(channel, fn) {
      current.handlers.set(channel, fn)
    }
  }
}
const origLoad = Module._load
Module._load = function patched(request, parent, isMain) {
  if (request === 'electron') return fakeElectron
  return origLoad.call(this, request, parent, isMain)
}

const bundleCache = new Map()
function loadModule(entry) {
  if (!bundleCache.has(entry)) {
    const built = esbuild.buildSync({
      entryPoints: [entry],
      bundle: true,
      write: false,
      format: 'cjs',
      platform: 'node',
      target: 'node20',
      external: ['electron'],
      logLevel: 'silent'
    })
    bundleCache.set(entry, built.outputFiles[0].text)
  }
  const mod = new Module(entry)
  mod.filename = entry
  mod.paths = Module._nodeModulePaths(path.dirname(entry))
  mod._compile(bundleCache.get(entry), entry)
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

// ---------------------------------------------------------------- PDF fixture

/** Hand-built PDF with mixed sizes, a CropBox, rotations, a font, line work and an annotation. */
const PAGE_SPECS = [
  {
    media: [0, 0, 612, 792],
    crop: [18, 18, 594, 774],
    rotate: 0,
    content: 'BT /F1 5 Tf 72 700 Td (Hairline 0.25pt vector label) Tj ET\n0.25 w 72 72 m 540 72 l S\n72 100 468 300 re S'
  },
  {
    media: [0, 0, 1008, 612],
    crop: null,
    rotate: 90,
    annot: true,
    content: 'BT /F1 6 Tf 72 480 Td (Landscape legal vector page) Tj ET\n0.25 w 50 50 900 500 re S'
  },
  {
    media: [0, 0, 595.28, 841.89],
    crop: null,
    rotate: 270,
    content: 'BT /F1 8 Tf 60 780 Td (A4 rotated page) Tj ET\n0.5 w 60 60 m 535 60 l S'
  }
]

function buildPdf(specs) {
  const objs = []
  const add = (body) => {
    objs.push(body)
    return objs.length
  }
  add('<< /Type /Catalog /Pages 2 0 R >>')
  add('PAGES')
  add('<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>')
  const kids = []
  for (const spec of specs) {
    const n = objs.length + 1
    let next = n + 2
    const annotNum = spec.annot ? next++ : 0
    const imageNum = spec.image ? next++ : 0
    const resources = `/Resources << /Font << /F1 3 0 R >>${imageNum ? ` /XObject << /Im1 ${imageNum} 0 R >>` : ''} >>`
    add(
      `<< /Type /Page /Parent 2 0 R /MediaBox [${spec.media.join(' ')}]` +
        `${spec.crop ? ` /CropBox [${spec.crop.join(' ')}]` : ''}` +
        `${spec.rotate ? ` /Rotate ${spec.rotate}` : ''} ${resources} /Contents ${n + 1} 0 R` +
        `${annotNum ? ` /Annots [${annotNum} 0 R]` : ''} >>`
    )
    add(`<< /Length ${spec.content.length} >>\nstream\n${spec.content}\nendstream`)
    if (annotNum) add('<< /Type /Annot /Subtype /Square /Rect [100 100 200 160] /C [1 0 0] /Contents (Reviewer note) /F 4 >>')
    if (imageNum) add('<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8 /Length 1 >>\nstream\n\u0000\nendstream')
    kids.push(n)
  }
  objs[1] = `<< /Type /Pages /Count ${kids.length} /Kids [${kids.map((k) => `${k} 0 R`).join(' ')}] >>`
  let out = '%PDF-1.7\n%âãÏÓ\n'
  const offsets = []
  objs.forEach((body, i) => {
    offsets.push(out.length)
    out += `${i + 1} 0 obj\n${body}\nendobj\n`
  })
  const xref = out.length
  out += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n`
  out += offsets.map((o) => `${String(o).padStart(10, '0')} 00000 n \n`).join('')
  out += `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`
  return Buffer.from(out, 'latin1')
}

function parseGeometry(bytes) {
  const text = bytes.toString('latin1')
  const pages = []
  const re = /\/Type \/Page \/Parent 2 0 R \/MediaBox \[([^\]]+)\](?: \/CropBox \[([^\]]+)\])?(?: \/Rotate (\d+))?/g
  let m
  while ((m = re.exec(text)) !== null) {
    pages.push({
      media: m[1].split(' ').map(Number),
      crop: m[2] ? m[2].split(' ').map(Number) : null,
      rotate: m[3] ? Number(m[3]) : 0
    })
  }
  const count = (needle) => text.split(needle).length - 1
  return {
    pages,
    squareAnnots: count('/Subtype /Square'),
    annotContents: count('(Reviewer note)'),
    helvetica: count('/BaseFont /Helvetica'),
    textBlocks: count('BT /F1'),
    lineOps: count(' l S'),
    rectOps: count(' re S'),
    images: count('/Subtype /Image')
  }
}

const FIXTURE = buildPdf(PAGE_SPECS)
const FIXTURE_SHA = sha256(FIXTURE)
const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47])

// ---------------------------------------------------------------- mocks for registerPrintIpc

function basePreflight(overrides) {
  return {
    source_sha256: '0'.repeat(64),
    pageCount: PAGE_SPECS.length,
    mixedPageSizes: true,
    distinctSizesPt: [],
    colorSpaces: [],
    outputIntents: [],
    totalFonts: 1,
    unembeddedFonts: 0,
    errorCount: 0,
    warningCount: 0,
    vectorReady: true,
    pages: [],
    findings: [],
    ...overrides
  }
}

/**
 * Electron-like lifecycle: quit() emits will-quit and the process only "exits"
 * when no listener prevented it. Returns a promise for the exit.
 */
function makeLifecycleApp() {
  const listeners = []
  const state = { quitCalls: 0, exited: false, exit: null }
  state.exit = new Promise((resolve) => {
    state.resolveExit = resolve
  })
  const app = {
    state,
    on(event, fn) {
      if (event === 'will-quit') listeners.push(fn)
    },
    quit() {
      state.quitCalls += 1
      let prevented = false
      for (const fn of listeners) fn({ preventDefault: () => (prevented = true) })
      if (!prevented && !state.exited) {
        state.exited = true
        state.resolveExit()
      }
    }
  }
  return app
}

async function committedQuit(mod) {
  const quitMod = loadModule(quitCleanupTsPath)
  const app = makeLifecycleApp()
  quitMod.registerQuitCleanup(app, {
    openBinders: () => [],
    releaseBinder: async () => undefined,
    hasPrintWork: () => mod.pendingPrintSpoolCount() > 0 || mod.pendingPrivateCopyCount() > 0,
    cleanupPrint: mod.cleanupPendingPrintSpools,
    timeoutMs: 5000
  })
  app.quit()
  await app.state.exit
}

function makeAdapter({ available = { available: true }, behavior = async () => ({ status: 'submitted' }) } = {}) {
  const adapter = {
    id: 'mock-interactive-print',
    availabilityChecks: 0,
    calls: [],
    isAvailable() {
      adapter.availabilityChecks += 1
      return available
    },
    async print(req) {
      const dir = path.dirname(req.pdfPath)
      adapter.calls.push({
        req,
        bytes: readFileSync(req.pdfPath),
        dirListing: readdirSync(dir),
        fileMode: statSync(req.pdfPath).mode & 0o777,
        dirMode: statSync(dir).mode & 0o777,
        dir
      })
      return behavior(req)
    }
  }
  return adapter
}

function setup({
  adapter,
  pdf = FIXTURE,
  pages = PAGE_SPECS.length,
  raster = [],
  hybrid = [],
  unknown = [],
  rawReport = null,
  hiddenDevTest = false,
  hooks = {},
  removeFolder
} = {}) {
  const engineCalls = []
  const exportedPaths = []
  const state = { trusted: true, sourcesAllowed: true }
  current.handlers = new Map()
  current.quit = []
  const mod = loadModule(printTsPath)
  mod.registerPrintIpc({
    assertTrusted: () => {
      if (!state.trusted) throw new Error('Untrusted renderer.')
    },
    assertSourcesAllowed: () => {
      if (!state.sourcesAllowed) throw new Error('Source file was not opened by the person.')
    },
    hiddenDevTest,
    systemPrint: adapter,
    ...(removeFolder ? { removeFolder } : {}),
    runEngine: async (cmd) => {
      engineCalls.push(cmd.cmd)
      if (cmd.cmd === 'export') {
        if (hooks.failExport) return { ok: false, error: 'Simulated export failure.' }
        mkdirSync(path.dirname(cmd.binder.output), { recursive: true })
        writeFileSync(cmd.binder.output, pdf)
        exportedPaths.push(cmd.binder.output)
        return { ok: true, result: { pages } }
      }
      if (cmd.cmd === 'print_preflight') {
        return { ok: true, result: basePreflight({ source_sha256: sha256(readFileSync(cmd.path)), pageCount: pages }) }
      }
      if (cmd.cmd === 'verify_vector_spool') {
        if (hooks.failVerify) return { ok: false, error: 'Simulated spool verification failure.' }
        const bytes = readFileSync(cmd.path)
        const digest = sha256(bytes)
        if (hooks.mutateDuringVerify) hooks.mutateDuringVerify(cmd.path)
        const notVector = [...raster, ...hybrid, ...unknown]
        const report = {
          spool_sha256: hooks.wrongDigest ? '1'.repeat(64) : digest,
          pageCount: hooks.wrongPageCount ?? pages,
          vectorPages: Array.from({ length: pages }, (_, i) => i + 1).filter((p) => !notVector.includes(p)),
          rasterWrappedPages: raster,
          hybridPages: hybrid,
          unknownPages: unknown,
          isVectorPreserved: notVector.length === 0
        }
        // rawReport replaces the classification fields, for reports an older or faulty engine could send.
        return { ok: true, result: rawReport ? { ...report, ...rawReport(report) } : report }
      }
      throw new Error(`Unexpected engine command in a vector print: ${cmd.cmd}`)
    }
  })
  const h = current.handlers
  return {
    mod,
    state,
    engineCalls,
    exportedPaths,
    // A committed quit through the exact production handler (quit-cleanup.ts, as wired in index.ts).
    quit: () => committedQuit(mod),
    prepare: (ev, spec = { sources: {} }) => h.get('print:preflight_prepare')(ev, spec),
    execute: (ev, req) => h.get('print:execute')(ev, req),
    binder: (ev, spec = { sources: {} }) => h.get('print:binder')(ev, spec)
  }
}

// ---------------------------------------------------------------- scenarios

async function main() {
  const beforeTempDirs = new Set(listPrintTempDirs())
  const prevShow = process.env.WPT_DEV_SHOW_WINDOW
  const prevUser = process.env.WPT_DEV_USERDATA
  delete process.env.WPT_DEV_SHOW_WINDOW
  delete process.env.WPT_DEV_USERDATA
  let checks = 0
  const check = (name) => {
    checks += 1
    return name
  }

  try {
    // Fixture sanity: the geometry parser sees what we built.
    const fixtureGeometry = parseGeometry(FIXTURE)
    assert.deepEqual(fixtureGeometry.pages, PAGE_SPECS.map((p) => ({ media: p.media, crop: p.crop, rotate: p.rotate })))

    // 1. Ordinary success for both actions: bytes at the interactive boundary equal the verified spool.
    for (const action of ['system_viewer', 'system_print']) {
      check(`success ${action}`)
      const adapter = makeAdapter()
      const h = setup({ adapter })
      const ev = makeFakeEvent(7)
      const prepared = await h.prepare(ev)
      assert.equal(h.mod.pendingPrintSpoolCount(), 1)
      assert.equal(adapter.calls.length, 0, 'no dialog before an explicit execute')
      assert.equal(adapter.availabilityChecks, 0)

      const result = await h.execute(ev, { spoolId: prepared.spoolId, action })
      assert.equal(adapter.calls.length, 1)
      const call = adapter.calls[0]
      assert.ok(call.bytes.equals(FIXTURE), 'the dialog receives the exact exported PDF bytes')
      assert.equal(call.req.sha256, FIXTURE_SHA)
      assert.equal(call.req.pages, PAGE_SPECS.length)
      assert.ok(call.req.pdfPath.endsWith('.pdf'))
      assert.deepEqual(call.dirListing, ['print-vector.pdf'], 'no PNG, HTML or other render artifacts beside the spool')
      assert.equal(call.bytes.includes(PNG_SIGNATURE), false)
      if (process.platform !== 'win32') {
        assert.equal(call.dirMode, 0o700)
        assert.equal(call.fileMode, 0o400)
      }
      assert.equal(result.outcome, 'printed')
      assert.equal(result.printed, true)
      assert.equal(result.viewerHandoff, false)
      assert.equal(result.vectorMode, true)
      assert.equal(result.cleanedUp, true)
      assert.equal(result.spoolVerification.spool_sha256, FIXTURE_SHA)
      assert.equal(result.spoolVerification.isVectorPreserved, true)
      assert.ok(!h.engineCalls.includes('page_export'), 'never rasterizes pages')
      assert.ok(h.engineCalls.includes('verify_vector_spool'))
      assert.equal(existsSync(call.dir), false, 'spool folder removed after the consumer finished')
      assert.equal(h.mod.pendingPrintSpoolCount(), 0)
    }

    // 2. Geometry, fonts, line work and annotations in the captured bytes.
    {
      check('geometry')
      const adapter = makeAdapter()
      const h = setup({ adapter })
      const ev = makeFakeEvent(7)
      const prepared = await h.prepare(ev)
      await h.execute(ev, { spoolId: prepared.spoolId, action: 'system_print' })
      const captured = parseGeometry(adapter.calls[0].bytes)
      assert.deepEqual(captured, fixtureGeometry)
      assert.equal(captured.pages.length, 3)
      assert.deepEqual(captured.pages.map((p) => p.rotate), [0, 90, 270])
      assert.deepEqual(captured.pages[0].crop, [18, 18, 594, 774])
      assert.equal(new Set(captured.pages.map((p) => p.media.join(' '))).size, 3, 'mixed page sizes preserved')
      assert.equal(captured.squareAnnots, 1)
      assert.equal(captured.annotContents, 1)
      assert.equal(captured.helvetica, 1)
      assert.equal(captured.textBlocks, 3)
      assert.equal(captured.lineOps, 2)
      assert.equal(captured.rectOps, 2)
      assert.equal(captured.images, 0)
    }

    // 3. Legacy single-call handler uses the same boundary in interactive mode.
    {
      check('print:binder interactive')
      const adapter = makeAdapter()
      const h = setup({ adapter })
      const result = await h.binder(makeFakeEvent(3))
      assert.equal(adapter.calls.length, 1)
      assert.ok(adapter.calls[0].bytes.equals(FIXTURE))
      assert.equal(result.outcome, 'printed')
      assert.equal(h.mod.pendingPrintSpoolCount(), 0)
    }

    // 4. Cancellation: before the dialog, and inside the dialog.
    {
      check('cancel before dialog')
      const adapter = makeAdapter()
      const h = setup({ adapter })
      const ev = makeFakeEvent(7)
      const prepared = await h.prepare(ev)
      const folder = path.dirname(h.exportedPaths[0])
      const result = await h.execute(ev, { spoolId: prepared.spoolId, action: 'cancel' })
      assert.equal(result.outcome, 'cancelled')
      assert.equal(result.printed, false)
      assert.equal(result.cleanedUp, true)
      assert.equal(adapter.calls.length, 0)
      assert.equal(adapter.availabilityChecks, 0)
      assert.equal(existsSync(folder), false)
      assert.equal(h.mod.pendingPrintSpoolCount(), 0)

      check('cancel inside dialog')
      const dialogAdapter = makeAdapter({ behavior: async () => ({ status: 'cancelled' }) })
      const h2 = setup({ adapter: dialogAdapter })
      const ev2 = makeFakeEvent(7)
      const prepared2 = await h2.prepare(ev2)
      const result2 = await h2.execute(ev2, { spoolId: prepared2.spoolId, action: 'system_print' })
      assert.equal(dialogAdapter.calls.length, 1)
      assert.equal(result2.outcome, 'cancelled')
      assert.equal(result2.printed, false)
      assert.equal(result2.vectorMode, false)
      assert.equal(result2.cleanedUp, true)
      assert.equal(existsSync(dialogAdapter.calls[0].dir), false)
      assert.equal(h2.mod.pendingPrintSpoolCount(), 0)
    }

    // 5. Refusals: headless, environment background mode, and unavailable platform.
    {
      check('headless refusal')
      const adapter = makeAdapter()
      const h = setup({ adapter, hiddenDevTest: true })
      const ev = makeFakeEvent(7)
      for (const action of ['system_viewer', 'system_print']) {
        const prepared = await h.prepare(ev)
        const folder = path.dirname(h.exportedPaths.at(-1))
        const result = await h.execute(ev, { spoolId: prepared.spoolId, action })
        assert.equal(result.outcome, 'failed')
        assert.equal(result.printed, false)
        assert.equal(result.vectorMode, false)
        assert.equal(result.cleanedUp, true)
        assert.match(result.reason, /disabled in background\/headless mode/)
        assert.equal(existsSync(folder), false)
      }
      assert.equal(adapter.calls.length, 0)
      assert.equal(adapter.availabilityChecks, 0, 'refused before the adapter is even consulted')
      assert.ok(!h.engineCalls.includes('verify_vector_spool'))
      const legacy = await h.binder(ev)
      assert.equal(legacy.outcome, 'cancelled')
      assert.equal(adapter.calls.length, 0)
      assert.equal(h.mod.pendingPrintSpoolCount(), 0)

      check('environment background refusal')
      process.env.WPT_DEV_SHOW_WINDOW = '0'
      process.env.WPT_DEV_USERDATA = path.join(workDir, 'userdata')
      try {
        const envAdapter = makeAdapter()
        const he = setup({ adapter: envAdapter, hiddenDevTest: false })
        const evEnv = makeFakeEvent(8)
        const preparedEnv = await he.prepare(evEnv)
        const resultEnv = await he.execute(evEnv, { spoolId: preparedEnv.spoolId, action: 'system_print' })
        assert.equal(resultEnv.outcome, 'failed')
        assert.match(resultEnv.reason, /background\/headless/)
        assert.equal(envAdapter.calls.length, 0)
        assert.equal(he.mod.pendingPrintSpoolCount(), 0)
      } finally {
        delete process.env.WPT_DEV_SHOW_WINDOW
        delete process.env.WPT_DEV_USERDATA
      }

      check('unavailable refusal offers vector save')
      const reason = 'Vector printing through the system print dialog is not available here. Choose Save vector spool to keep a vector PDF.'
      const unavailable = makeAdapter({ available: { available: false, reason } })
      const hu = setup({ adapter: unavailable })
      const evU = makeFakeEvent(9)
      const preparedU = await hu.prepare(evU)
      const resultU = await hu.execute(evU, { spoolId: preparedU.spoolId, action: 'system_viewer' })
      assert.equal(resultU.outcome, 'failed')
      assert.equal(resultU.printed, false)
      assert.equal(resultU.vectorMode, false)
      assert.equal(resultU.viewerHandoff, false)
      assert.equal(resultU.cleanedUp, true)
      assert.match(resultU.reason, /Save vector spool/)
      assert.equal(unavailable.calls.length, 0)
      assert.ok(!hu.engineCalls.includes('page_export'), 'no raster fallback')
      assert.equal(hu.mod.pendingPrintSpoolCount(), 0)
    }

    // 6. Failure cleanup. Every failure leaves no folder behind and never reaches the dialog unless verified.
    {
      const failureCases = [
        {
          name: 'adapter throws',
          adapter: makeAdapter({
            behavior: async () => {
              throw new Error('Dialog host exploded.')
            }
          }),
          expectCalls: 1,
          expectReason: /Dialog host exploded/
        },
        {
          name: 'adapter reports failure',
          adapter: makeAdapter({ behavior: async () => ({ status: 'failed', reason: 'Printer subsystem offline.' }) }),
          expectCalls: 1,
          expectReason: /Printer subsystem offline.*Save vector spool/
        },
        { name: 'verification fails', hooks: { failVerify: true }, expectCalls: 0, expectReason: /Simulated spool verification failure/ },
        { name: 'verification digest mismatch', hooks: { wrongDigest: true }, expectCalls: 0, expectReason: /did not match its verification report/ },
        { name: 'verification page count mismatch', hooks: { wrongPageCount: 99 }, expectCalls: 0, expectReason: /did not match its verification report/ },
        {
          name: 'spool changed during verification',
          hooks: {
            mutateDuringVerify: (file) => {
              chmodSync(file, 0o600)
              writeFileSync(file, Buffer.concat([FIXTURE, Buffer.from('\n% tampered\n')]))
            }
          },
          expectCalls: 0,
          expectReason: /changed during verification/
        }
      ]
      for (const fc of failureCases) {
        check(`failure cleanup: ${fc.name}`)
        const adapter = fc.adapter ?? makeAdapter()
        const h = setup({ adapter, hooks: fc.hooks })
        const ev = makeFakeEvent(7)
        const prepared = await h.prepare(ev)
        const folder = path.dirname(h.exportedPaths[0])
        const result = await h.execute(ev, { spoolId: prepared.spoolId, action: 'system_print' })
        assert.equal(result.outcome, 'failed', fc.name)
        assert.equal(result.printed, false, fc.name)
        assert.equal(result.vectorMode, false, fc.name)
        assert.equal(result.cleanedUp, true, fc.name)
        assert.match(result.reason, fc.expectReason, fc.name)
        assert.equal(adapter.calls.length, fc.expectCalls, fc.name)
        assert.equal(existsSync(folder), false, `${fc.name}: folder removed`)
        assert.equal(h.mod.pendingPrintSpoolCount(), 0, fc.name)
      }

      check('failure cleanup: spool tampered after preflight')
      const adapter = makeAdapter()
      const h = setup({ adapter })
      const ev = makeFakeEvent(7)
      const prepared = await h.prepare(ev)
      const spool = h.exportedPaths[0]
      writeFileSync(spool, Buffer.concat([FIXTURE, Buffer.from('\n% edited after preflight\n')]))
      const result = await h.execute(ev, { spoolId: prepared.spoolId, action: 'system_print' })
      assert.equal(result.outcome, 'failed')
      assert.match(result.reason, /changed after preflight/)
      assert.equal(adapter.calls.length, 0)
      assert.ok(!h.engineCalls.includes('verify_vector_spool'))
      assert.equal(existsSync(path.dirname(spool)), false)

      check('failure cleanup: export failure')
      const exportAdapter = makeAdapter()
      const he = setup({ adapter: exportAdapter, hooks: { failExport: true } })
      await assert.rejects(() => he.prepare(makeFakeEvent(7)), /Simulated export failure/)
      assert.equal(he.mod.pendingPrintSpoolCount(), 0)
      assert.equal(exportAdapter.calls.length, 0)
    }

    // 7. Never label raster as vector.
    {
      check('raster-wrapped page is not labelled vector')
      const adapter = makeAdapter()
      const h = setup({ adapter, raster: [2] })
      const ev = makeFakeEvent(7)
      const prepared = await h.prepare(ev)
      const result = await h.execute(ev, { spoolId: prepared.spoolId, action: 'system_print' })
      assert.equal(result.outcome, 'printed')
      assert.equal(result.printed, true)
      assert.equal(result.vectorMode, false)
      assert.match(result.reason, /Page\(s\) 2 are scanned images/)
      assert.match(result.reason, /source is not fully vector/)
      assert.ok(adapter.calls[0].bytes.equals(FIXTURE))

      check('raster image fixture is not mistaken for vector')
      const rasterPdf = buildPdf([{ media: [0, 0, 612, 792], rotate: 0, image: true, content: 'q 612 0 0 792 0 0 cm /Im1 Do Q' }])
      assert.equal(parseGeometry(rasterPdf).images, 1)
    }

    // 7b. An empty scanned-page list is not proof of vector. A blank, hybrid or unconfirmed page sits in
    //     no scanned list, so the system print must not claim vector for it. The print is still allowed
    //     and the exact verified bytes still reach the (fake) dialog; only the claim changes.
    {
      const unverified = [
        {
          name: 'blank page',
          options: { unknown: [2] },
          reason: [/Page\(s\) 2 could not be confirmed as vector or image content/, /source is not verified as fully vector/]
        },
        {
          name: 'hybrid page',
          options: { hybrid: [1] },
          reason: [/Page\(s\) 1 combine vector content with images/, /source is not fully vector/]
        },
        {
          name: 'scanned, hybrid and unknown pages together',
          options: { raster: [1], hybrid: [2], unknown: [3] },
          reason: [
            /Page\(s\) 1 are scanned images/,
            /Page\(s\) 2 combine vector content with images/,
            /Page\(s\) 3 could not be confirmed/,
            /source is not fully vector/
          ]
        },
        {
          name: 'empty scanned list with a page in no list',
          options: { rawReport: () => ({ vectorPages: [1, 3], rasterWrappedPages: [], isVectorPreserved: true }) },
          reason: [/did not confirm vector content on every page/, /not verified as fully vector/]
        },
        {
          name: 'flag true but an unknown page is listed',
          options: { unknown: [2], rawReport: () => ({ isVectorPreserved: true }) },
          reason: [/Page\(s\) 2 could not be confirmed/]
        },
        {
          name: 'report without page lists',
          options: { rawReport: () => ({ vectorPages: undefined, isVectorPreserved: true }) },
          reason: [/did not confirm vector content on every page/, /not verified as fully vector/]
        },
        {
          name: 'repeated page number',
          options: { rawReport: () => ({ vectorPages: [1, 1, 3], isVectorPreserved: true }) },
          reason: [/did not confirm vector content on every page/]
        }
      ]
      for (const u of unverified) {
        check(`unverified page is not labelled vector: ${u.name}`)
        const adapter = makeAdapter()
        const h = setup({ adapter, ...u.options })
        const ev = makeFakeEvent(7)
        const prepared = await h.prepare(ev)
        const folder = path.dirname(h.exportedPaths[0])
        const result = await h.execute(ev, { spoolId: prepared.spoolId, action: 'system_print' })
        assert.equal(result.outcome, 'printed', u.name)
        assert.equal(result.printed, true, u.name)
        assert.equal(result.vectorMode, false, `${u.name}: no vector claim for an unconfirmed page`)
        for (const pattern of u.reason) assert.match(result.reason, pattern, u.name)
        assert.equal(adapter.calls.length, 1, u.name)
        assert.ok(adapter.calls[0].bytes.equals(FIXTURE), `${u.name}: the dialog still gets the exact verified bytes`)
        assert.equal(result.cleanedUp, true, u.name)
        assert.equal(existsSync(folder), false, `${u.name}: folder removed`)
        assert.equal(h.mod.pendingPrintSpoolCount(), 0, u.name)
      }

      // A report that confirms every page as vector keeps the vector claim and adds no note.
      check('every page confirmed as vector keeps the claim')
      const confirmedAdapter = makeAdapter()
      const hc = setup({ adapter: confirmedAdapter })
      const evC = makeFakeEvent(7)
      const preparedC = await hc.prepare(evC)
      const resultC = await hc.execute(evC, { spoolId: preparedC.spoolId, action: 'system_viewer' })
      assert.equal(resultC.vectorMode, true)
      assert.doesNotMatch(resultC.reason, /not verified|not fully vector|did not confirm/)

      // Cancelling inside the dialog never claims vector, whatever the report said.
      check('cancelled print with an unconfirmed page claims nothing')
      const cancelAdapter = makeAdapter({ behavior: async () => ({ status: 'cancelled' }) })
      const hx = setup({ adapter: cancelAdapter, unknown: [2] })
      const evX = makeFakeEvent(7)
      const preparedX = await hx.prepare(evX)
      const resultX = await hx.execute(evX, { spoolId: preparedX.spoolId, action: 'system_print' })
      assert.equal(resultX.outcome, 'cancelled')
      assert.equal(resultX.vectorMode, false)
      assert.equal(resultX.printed, false)
    }

    // 8. Trust, source restriction, sender binding, one-use, cleanup after the consumer finishes.
    {
      check('source restriction')
      const adapter = makeAdapter()
      const h = setup({ adapter })
      h.state.sourcesAllowed = false
      await assert.rejects(() => h.prepare(makeFakeEvent(7)), /was not opened by the person/)
      assert.equal(h.engineCalls.length, 0, 'no export for a source the person did not open')
      assert.equal(h.mod.pendingPrintSpoolCount(), 0)

      check('renderer trust')
      const ht = setup({ adapter })
      const evT = makeFakeEvent(7)
      const preparedT = await ht.prepare(evT)
      ht.state.trusted = false
      await assert.rejects(() => ht.execute(evT, { spoolId: preparedT.spoolId, action: 'system_print' }), /Untrusted renderer/)
      await assert.rejects(() => ht.prepare(evT), /Untrusted renderer/)
      assert.equal(adapter.calls.length, 0)
      ht.state.trusted = true
      await ht.mod.cleanupPendingPrintSpools()
      assert.equal(ht.mod.pendingPrintSpoolCount(), 0)

      check('sender binding')
      const hb = setup({ adapter })
      const evA = makeFakeEvent(100)
      const evB = makeFakeEvent(101)
      const preparedB = await hb.prepare(evA)
      await assert.rejects(() => hb.execute(evB, { spoolId: preparedB.spoolId, action: 'system_print' }), /belongs to another window/)
      assert.equal(adapter.calls.length, 0)
      assert.equal(hb.mod.pendingPrintSpoolCount(), 1, 'a foreign sender cannot consume or cancel the spool')
      await assert.rejects(() => hb.execute(evB, { spoolId: preparedB.spoolId, action: 'cancel' }), /belongs to another window/)
      const okB = await hb.execute(evA, { spoolId: preparedB.spoolId, action: 'system_print' })
      assert.equal(okB.outcome, 'printed')

      check('one-use expiration')
      await assert.rejects(() => hb.execute(evA, { spoolId: preparedB.spoolId, action: 'system_print' }), /no longer available/)
      await assert.rejects(() => hb.execute(evA, { spoolId: 'does-not-exist', action: 'system_print' }), /no longer available/)
      await assert.rejects(() => hb.execute(evA, { spoolId: preparedB.spoolId, action: 'shell_open' }), /Invalid print action/)

      check('window gone before execute disposes the spool')
      const hg = setup({ adapter })
      const evG = makeFakeEvent(55)
      const preparedG = await hg.prepare(evG)
      const folderG = path.dirname(hg.exportedPaths[0])
      evG.sender.emit('destroyed')
      // The pending count only reaches zero after the removal finished.
      await waitFor(() => hg.mod.pendingPrintSpoolCount() === 0, 'spool disposal after window destroyed')
      assert.equal(existsSync(folderG), false)
      await assert.rejects(() => hg.execute(evG, { spoolId: preparedG.spoolId, action: 'system_print' }), /no longer available/)

      check('pending count stays until the asynchronous removal completes')
      let releaseRemoval
      const removalGate = new Promise((resolve) => {
        releaseRemoval = resolve
      })
      let removalStarted = 0
      const hs = setup({
        adapter,
        removeFolder: async (folder) => {
          removalStarted += 1
          await removalGate
          rmSync(folder, { recursive: true, force: true })
        }
      })
      const evS = makeFakeEvent(56)
      await hs.prepare(evS)
      const folderS = path.dirname(hs.exportedPaths[0])
      evS.sender.emit('destroyed')
      await waitFor(() => removalStarted === 1, 'removal start')
      await tick()
      assert.equal(hs.mod.pendingPrintSpoolCount(), 1, 'still pending while the directory removal is in flight')
      assert.equal(existsSync(folderS), true)
      const cleanup = hs.mod.cleanupPendingPrintSpools()
      await tick()
      assert.equal(removalStarted, 1, 'a second trigger joins the removal in flight')
      releaseRemoval()
      await cleanup
      assert.equal(hs.mod.pendingPrintSpoolCount(), 0)
      assert.equal(existsSync(folderS), false)

      check('cleanup waits for the consumer; second use is refused')
      let release
      const gate = new Promise((resolve) => {
        release = resolve
      })
      const gated = makeAdapter({ behavior: async () => (await gate, { status: 'submitted' }) })
      const hw = setup({ adapter: gated })
      const evW = makeFakeEvent(66)
      const preparedW = await hw.prepare(evW)
      const inFlight = hw.execute(evW, { spoolId: preparedW.spoolId, action: 'system_print' })
      await waitFor(() => gated.calls.length === 1, 'adapter call')
      const folderW = gated.calls[0].dir
      await assert.rejects(() => hw.execute(evW, { spoolId: preparedW.spoolId, action: 'system_print' }), /already in use/)
      await assert.rejects(() => hw.execute(evW, { spoolId: preparedW.spoolId, action: 'cancel' }), /already in use/)
      evW.sender.emit('did-start-navigation')
      evW.sender.emit('destroyed')
      await tick()
      await tick()
      assert.equal(existsSync(gated.calls[0].req.pdfPath), true, 'file stays while the dialog still holds it')
      assert.equal(hw.mod.pendingPrintSpoolCount(), 1)
      release()
      const finished = await inFlight
      assert.equal(finished.outcome, 'printed')
      assert.equal(finished.cleanedUp, true)
      assert.equal(gated.calls.length, 1, 'the dialog opened exactly once')
      assert.equal(existsSync(folderW), false)
      assert.equal(hw.mod.pendingPrintSpoolCount(), 0)

      check('committed quit cleanup (print.ts registers no quit hook of its own)')
      const hq = setup({ adapter })
      await hq.prepare(makeFakeEvent(77))
      const folderQ = path.dirname(hq.exportedPaths[0])
      assert.equal(current.quit.length, 0, 'no competing before-quit or will-quit hook in print.ts')
      await hq.quit()
      // The process only exits after the removal finished: no polling.
      assert.equal(hq.mod.pendingPrintSpoolCount(), 0)
      assert.equal(existsSync(folderQ), false)

      check('failed cleanup never reports cleanedUp true')
      const cleanupCases = [
        { name: 'cancel', action: 'cancel', outcome: 'cancelled' },
        { name: 'system print', action: 'system_print', outcome: 'printed' },
        { name: 'system print adapter failure', action: 'system_print', outcome: 'failed', behavior: async () => ({ status: 'failed', reason: 'Printer offline.' }) },
        { name: 'system print cancelled in dialog', action: 'system_print', outcome: 'cancelled', behavior: async () => ({ status: 'cancelled' }) },
        { name: 'headless refusal', action: 'system_print', outcome: 'failed', hiddenDevTest: true },
        { name: 'virtual capture', action: 'virtual_capture', outcome: 'virtual_captured', hiddenDevTest: true }
      ]
      for (const cc of cleanupCases) {
        for (const mode of ['rejects', 'leaves folder']) {
          const label = `${cc.name} (removal ${mode})`
          let failing = true
          const remover = async (folder) => {
            if (failing && mode === 'rejects') throw new Error('EBUSY: simulated locked folder')
            if (failing) return // reports success but leaves the folder in place
            rmSync(folder, { recursive: true, force: true })
          }
          const cadapter = makeAdapter(cc.behavior ? { behavior: cc.behavior } : {})
          const hc = setup({ adapter: cadapter, hiddenDevTest: cc.hiddenDevTest === true, removeFolder: remover })
          const evC = makeFakeEvent(88)
          const preparedC = await hc.prepare(evC)
          const folderC = path.dirname(hc.exportedPaths[0])
          const request = { spoolId: preparedC.spoolId, action: cc.action }
          let outFile = null
          if (cc.action === 'virtual_capture') {
            outFile = path.join(workDir, `cleanup-${cc.name.replace(/\W+/g, '-')}-${mode.replace(/\W+/g, '-')}.pdf`)
            request.dpi = 300
            request.captureOutput = outFile
          }
          const platformDescriptor = Object.getOwnPropertyDescriptor(process, 'platform')
          if (cc.action === 'virtual_capture') Object.defineProperty(process, 'platform', { value: 'linux', configurable: true })
          let resultC
          try {
            resultC = await hc.execute(evC, request)
          } finally {
            Object.defineProperty(process, 'platform', platformDescriptor)
          }
          assert.equal(resultC.outcome, cc.outcome, label)
          assert.equal(resultC.cleanedUp, false, `${label}: cleanedUp must be false when the folder is still there`)
          assert.equal(existsSync(folderC), true, label)
          assert.equal(hc.mod.pendingPrintSpoolCount(), 1, `${label}: stays pending so cleanup can retry`)
          await assert.rejects(() => hc.execute(evC, request), /no longer available/, label)
          failing = false
          await hc.mod.cleanupPendingPrintSpools()
          assert.equal(hc.mod.pendingPrintSpoolCount(), 0, label)
          assert.equal(existsSync(folderC), false, label)
        }
      }
    }

    // 9. Virtual capture support is retained (platform pinned so no system tool runs).
    {
      check('virtual capture retained')
      const adapter = makeAdapter()
      const h = setup({ adapter, hiddenDevTest: true })
      const ev = makeFakeEvent(7)
      const out = path.join(workDir, 'virtual-300.pdf')
      const original = Object.getOwnPropertyDescriptor(process, 'platform')
      Object.defineProperty(process, 'platform', { value: 'linux', configurable: true })
      let result
      try {
        const prepared = await h.prepare(ev)
        result = await h.execute(ev, { spoolId: prepared.spoolId, action: 'virtual_capture', dpi: 300, captureOutput: out })
      } finally {
        Object.defineProperty(process, 'platform', original)
      }
      assert.equal(result.outcome, 'virtual_captured')
      assert.equal(result.printed, false)
      assert.equal(result.virtualCapture.mode, 'vector_pdf_passthrough')
      assert.ok(readFileSync(out).equals(FIXTURE))
      assert.equal(result.cleanedUp, true)
      assert.equal(adapter.calls.length, 0)
      assert.equal(h.mod.pendingPrintSpoolCount(), 0)
    }

    // 10. Production Electron adapter against fake window and session classes.
    {
      const sys = loadModule(printSystemTsPath)
      const spoolDir = path.join(workDir, 'adapter')
      mkdirSync(spoolDir, { recursive: true })
      const spool = path.join(spoolDir, 'print-vector.pdf')
      writeFileSync(spool, FIXTURE)
      const request = { pdfPath: spool, sha256: FIXTURE_SHA, pages: 3 }

      const VIEWER_URL = 'chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/index.html'
      const BLANK = 'about:blank'
      // One viewer step runs per event-loop turn after loadURL resolves, like the
      // real viewer frame arriving after the document load. `frames` is the child
      // frame tree after the step; `emit` fires a did-frame-finish-load for a child frame.
      const READY_STEPS = [{ frames: [VIEWER_URL], emit: true }]
      const PDF_EMBED = 'application/x-google-chrome-pdf'
      // What the real viewer's probe returned in the hidden Electron run: the
      // frame exists and the page is complete, but nothing has loaded yet.
      const probeJson = (over = {}) =>
        JSON.stringify({
          hasViewer: true,
          readyState: 'complete',
          loadState: 'success',
          loadProgress: 100,
          docLength: 3,
          embedType: PDF_EMBED,
          ...over
        })
      const LOADING_JSON = probeJson({ loadState: 'loading', loadProgress: 0, docLength: 0, embedType: null })
      const makeHost = ({
        printResult = { success: true, failureReason: '' },
        loadError = null,
        throwOnPrint = false,
        steps = READY_STEPS,
        onConstruct = null,
        // The viewer reports loaded this long after loadURL (a real timer in the fake, not in the adapter).
        loadDelayMs = 0,
        // Overrides what the viewer probe returns. Gets { index, url, loaded } and may throw or hang.
        probe = null
      } = {}) => {
        const state = { windows: [], sessions: [], partitions: [], printCalls: [], jsCalls: [] }
        class FakeWindow {
          constructor(options) {
            this.options = options
            this.destroyed = false
            this.loadedUrl = null
            this.openHandler = null
            this.listeners = new Map()
            this.mainUrl = BLANK
            this.childFrames = []
            this.stepsRun = 0
            this.readyAt = Infinity
            this.frameCache = new Map()
            state.windows.push(this)
            if (onConstruct) onConstruct(this)
            const self = this
            this.webContents = {
              get mainFrame() {
                return self.mainFrameObject()
              },
              print: (printOptions, callback) => {
                if (throwOnPrint) throw new Error('Native print refused.')
                state.printCalls.push({
                  options: printOptions,
                  url: this.loadedUrl,
                  bytes: readFileSync(fileURLToPath(this.loadedUrl)),
                  destroyedAtPrint: this.destroyed,
                  framesAtPrint: this.childFrames.map((spec) => (typeof spec === 'string' ? spec : spec.url)),
                  mainAtPrint: this.mainUrl,
                  stepsRunAtPrint: this.stepsRun,
                  // A frame that exists before the PDF is loaded prints one page with only the file name.
                  viewerLoadedAtPrint: this.isLoaded(),
                  jsCallsAtPrint: state.jsCalls.length
                })
                callback(printResult.success, printResult.failureReason)
              },
              setWindowOpenHandler: (handler) => {
                this.openHandler = handler
              },
              on: (event, listener) => {
                this.listeners.set(event, [...(this.listeners.get(event) ?? []), listener])
              },
              removeListener: (event, listener) => {
                this.listeners.set(event, (this.listeners.get(event) ?? []).filter((fn) => fn !== listener))
              }
            }
          }
          emit(event, ...args) {
            for (const fn of [...(this.listeners.get(event) ?? [])]) fn({}, ...args)
          }
          isLoaded() {
            return Date.now() >= this.readyAt
          }
          mainFrameObject() {
            const self = this
            const main = {
              url: this.mainUrl,
              get frames() {
                return self.buildFrames(self.childFrames, () => main, 'root')
              }
            }
            return main
          }
          // Frame objects are cached so a frame keeps its identity between reads, like Electron's.
          // A spec is a URL, or { url, children, parentUrl, noJs } for nesting and odd shapes.
          buildFrames(specs, parentOf, keyPath) {
            const self = this
            return specs.map((spec, i) => {
              const s = typeof spec === 'string' ? { url: spec } : spec
              const key = `${keyPath}/${i}:${s.url}`
              let frame = self.frameCache.get(key)
              if (!frame) {
                frame = {
                  url: s.url,
                  get parent() {
                    return s.parentUrl !== undefined ? { url: s.parentUrl, frames: [] } : parentOf()
                  },
                  get frames() {
                    return self.buildFrames(s.children ?? [], () => frame, key)
                  },
                  executeJavaScript: s.noJs
                    ? undefined
                    : (code) => {
                        const index = state.jsCalls.length
                        state.jsCalls.push({ url: s.url, code, key, stepsRun: self.stepsRun })
                        const context = { index, url: s.url, loaded: self.isLoaded() }
                        if (probe) return Promise.resolve().then(() => probe(context))
                        return Promise.resolve(context.loaded ? probeJson() : LOADING_JSON)
                      }
                }
                self.frameCache.set(key, frame)
              }
              return frame
            })
          }
          listenerCount() {
            return [...this.listeners.values()].reduce((n, list) => n + list.length, 0)
          }
          async loadURL(url) {
            if (loadError) throw new Error(loadError)
            this.loadedUrl = url
            this.mainUrl = url
            this.readyAt = Date.now() + loadDelayMs
            const run = (index) => {
              if (index >= steps.length || this.destroyed) return
              setImmediate(() => {
                if (this.destroyed) return
                const step = steps[index]
                this.stepsRun = index + 1
                if (step.main) this.mainUrl = step.main === 'spool' ? url : step.main
                if (step.frames) this.childFrames = step.frames
                if (step.gone) this.emit('render-process-gone', { reason: 'crashed' })
                if (step.emit) this.emit('did-frame-finish-load', false, 1, 2)
                if (step.emitMain) this.emit('did-frame-finish-load', true, 1, 1)
                run(index + 1)
              })
            }
            run(0)
          }
          isDestroyed() {
            return this.destroyed
          }
          destroy() {
            this.destroyed = true
          }
        }
        const session = {
          fromPartition(partition) {
            state.partitions.push(partition)
            const s = {
              filter: null,
              permission: null,
              webRequest: {
                onBeforeRequest(fn) {
                  s.filter = fn
                }
              },
              setPermissionRequestHandler(fn) {
                s.permission = fn
              }
            }
            state.sessions.push(s)
            return s
          }
        }
        return { host: { BrowserWindow: FakeWindow, session }, state }
      }
      const verdict = (session, url) => {
        let cancelled
        session.filter({ url }, (response) => {
          cancelled = response.cancel
        })
        return cancelled === false
      }

      check('adapter platform gate')
      for (const platform of ['linux', 'freebsd']) {
        const { host, state } = makeHost()
        const adapter = sys.createElectronPdfPrintAdapter({ electron: host, platform, viewerReadyTimeoutMs: 2000 })
        const availability = adapter.isAvailable()
        assert.equal(availability.available, false)
        assert.match(availability.reason, /macOS and Windows only/)
        assert.match(availability.reason, /Save vector spool/)
        const refused = await adapter.print(request)
        assert.equal(refused.status, 'failed')
        assert.equal(state.windows.length, 0, 'no window is created where printing is unavailable')
      }
      const noSession = sys.createElectronPdfPrintAdapter({
        electron: { BrowserWindow: makeHost().host.BrowserWindow },
        platform: 'darwin',
        viewerReadyTimeoutMs: 2000
      })
      assert.equal(noSession.isAvailable().available, false)

      for (const platform of ['darwin', 'win32']) {
        check(`adapter interactive print ${platform}`)
        const { host, state } = makeHost()
        const adapter = sys.createElectronPdfPrintAdapter({ electron: host, platform, viewerReadyTimeoutMs: 2000 })
        assert.deepEqual(adapter.isAvailable(), { available: true })
        assert.equal(state.windows.length, 0, 'availability check creates nothing')
        const result = await adapter.print(request)
        assert.deepEqual(result, { status: 'submitted' })
        assert.equal(state.windows.length, 1)
        assert.equal(state.printCalls.length, 1)
        const call = state.printCalls[0]
        assert.equal(call.options.silent, false, 'the OS dialog is always shown')
        // The window loads the adapter's private copy, never the original pathname.
        assert.notEqual(call.url, pathToFileURL(spool).href)
        assert.ok(call.url.endsWith('.pdf'))
        assert.ok(call.bytes.equals(FIXTURE), 'the print window loads the exact verified spool bytes')
        assert.equal(call.mainAtPrint, call.url)
        assert.deepEqual(call.framesAtPrint, [VIEWER_URL], 'the dialog opens only after the PDF viewer frame is present')
        assert.equal(call.stepsRunAtPrint, READY_STEPS.length)
        const copyFolder = path.dirname(fileURLToPath(call.url))
        assert.equal(existsSync(copyFolder), false, 'private copy removed after the dialog')
        assert.equal(state.windows[0].listenerCount(), 1, 'viewer listeners are detached; only the navigation guard remains')
        assert.deepEqual(parseGeometry(call.bytes), fixtureGeometry)
        const win = state.windows[0]
        const prefs = win.options.webPreferences
        assert.equal(win.options.show, false)
        assert.equal(prefs.sandbox, true)
        assert.equal(prefs.contextIsolation, true)
        assert.equal(prefs.nodeIntegration, false)
        assert.equal(prefs.webSecurity, true)
        assert.equal(prefs.session, state.sessions[0])
        assert.equal(state.partitions.length, 1)
        assert.ok(!state.partitions[0].startsWith('persist:'), 'in-memory session only')
        assert.deepEqual(win.openHandler(), { action: 'deny' })
        let prevented = false
        win.listeners.get('will-navigate')[0]({ preventDefault: () => (prevented = true) })
        assert.equal(prevented, true)
        const s = state.sessions[0]
        assert.equal(verdict(s, call.url), true)
        assert.equal(verdict(s, pathToFileURL(spool).href), false, 'the original pathname is not loadable')
        assert.equal(verdict(s, 'chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/index.html'), true)
        for (const blocked of [
          'https://example.com/a.pdf',
          'http://example.com/',
          'wss://example.com/socket',
          'ftp://example.com/x',
          pathToFileURL(path.join(spoolDir, 'other.pdf')).href,
          'file:///etc/hosts',
          'not a url'
        ]) {
          assert.equal(verdict(s, blocked), false, `blocked: ${blocked}`)
        }
        let granted = true
        s.permission(null, 'media', (value) => (granted = value))
        assert.equal(granted, false)
        assert.equal(win.destroyed, true)
        assert.equal(call.destroyedAtPrint, false)
        assert.ok(readFileSync(spool).equals(FIXTURE), 'adapter never modifies the spool')
      }

      check('adapter cancel and failure mapping')
      {
        const cancelled = makeHost({ printResult: { success: false, failureReason: 'cancelled' } })
        const rc = await sys.createElectronPdfPrintAdapter({ electron: cancelled.host, platform: 'darwin', viewerReadyTimeoutMs: 2000 }).print(request)
        assert.deepEqual(rc, { status: 'cancelled' })
        assert.equal(cancelled.state.windows[0].destroyed, true)

        const failed = makeHost({ printResult: { success: false, failureReason: 'Printer offline' } })
        const rf = await sys.createElectronPdfPrintAdapter({ electron: failed.host, platform: 'win32', viewerReadyTimeoutMs: 2000 }).print(request)
        assert.deepEqual(rf, { status: 'failed', reason: 'Printer offline' })
        assert.equal(failed.state.windows[0].destroyed, true)

        const loadFails = makeHost({ loadError: 'ERR_FILE_NOT_FOUND' })
        const rl = await sys.createElectronPdfPrintAdapter({ electron: loadFails.host, platform: 'darwin', viewerReadyTimeoutMs: 2000 }).print(request)
        assert.equal(rl.status, 'failed')
        assert.match(rl.reason, /ERR_FILE_NOT_FOUND/)
        assert.equal(loadFails.state.windows[0].destroyed, true)

        const printThrows = makeHost({ throwOnPrint: true })
        const rt = await sys.createElectronPdfPrintAdapter({ electron: printThrows.host, platform: 'darwin', viewerReadyTimeoutMs: 2000 }).print(request)
        assert.equal(rt.status, 'failed')
        assert.match(rt.reason, /Native print refused/)
        assert.equal(printThrows.state.windows[0].destroyed, true)
      }

      check('adapter refuses bytes that differ from the verified spool')
      {
        const { host, state } = makeHost()
        const adapter = sys.createElectronPdfPrintAdapter({ electron: host, platform: 'darwin', viewerReadyTimeoutMs: 2000 })
        const wrongHash = await adapter.print({ ...request, sha256: '2'.repeat(64) })
        assert.equal(wrongHash.status, 'failed')
        assert.match(wrongHash.reason, /changed before the print dialog/)
        const notPdf = path.join(spoolDir, 'not-a-pdf.pdf')
        writeFileSync(notPdf, Buffer.from('PK\u0003\u0004 not a pdf at all'))
        const wrongKind = await adapter.print({ pdfPath: notPdf, sha256: sha256(readFileSync(notPdf)), pages: 1 })
        assert.equal(wrongKind.status, 'failed')
        const missing = await adapter.print({ pdfPath: path.join(spoolDir, 'missing.pdf'), sha256: FIXTURE_SHA, pages: 3 })
        assert.equal(missing.status, 'failed')
        assert.equal(state.windows.length, 0, 'no window for refused bytes')
        assert.equal(state.printCalls.length, 0)
      }

      const adapterFor = (host, timeoutMs = 2000, platform = 'darwin') =>
        sys.createElectronPdfPrintAdapter({ electron: host, platform, viewerReadyTimeoutMs: timeoutMs, viewerPollMs: 5 })
      const viewerCopies = () => readdirSync(tmpdir()).filter((n) => n.startsWith('ledgerpdf-print-view-'))

      check('adapter waits for the document-specific PDF viewer, ignoring blank and unrelated frames')
      {
        const before = viewerCopies()
        const { host, state } = makeHost({
          steps: [
            { frames: [BLANK], emit: true },
            { frames: [BLANK, 'https://example.com/ad.html'], emit: true },
            { frames: [BLANK, 'chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/index.html'], emit: true },
            { emitMain: true },
            { frames: [BLANK, VIEWER_URL], emit: true }
          ]
        })
        const result = await adapterFor(host).print(request)
        assert.deepEqual(result, { status: 'submitted' })
        assert.equal(state.printCalls.length, 1)
        assert.equal(state.printCalls[0].stepsRunAtPrint, 5, 'no print before the viewer step')
        assert.ok(state.printCalls[0].framesAtPrint.includes(VIEWER_URL))
        assert.ok(state.printCalls[0].bytes.equals(FIXTURE))
        assert.equal(state.printCalls[0].viewerLoadedAtPrint, true)
        assert.ok(state.jsCalls.length >= 1 && state.jsCalls.every((c) => c.url === VIEWER_URL), 'script ran only in the viewer frame')
        assert.equal(state.windows[0].destroyed, true)
        assert.deepEqual(viewerCopies(), before)
      }

      check('adapter fails closed when the viewer is missing')
      {
        const missingCases = [
          { name: 'no frame ever loads', steps: [] },
          { name: 'only a blank frame loads', steps: [{ frames: [BLANK], emit: true }] },
          { name: 'only unrelated frames load', steps: [{ frames: [BLANK, 'https://example.com/'], emit: true }, { frames: ['chrome-untrusted://other/'], emit: true }] },
          { name: 'main frame is another document', steps: [{ main: 'file:///elsewhere/other.pdf', frames: [VIEWER_URL], emit: true }] }
        ]
        const before = viewerCopies()
        for (const mc of missingCases) {
          const { host, state } = makeHost({ steps: mc.steps })
          const started = Date.now()
          const result = await adapterFor(host, 60).print(request)
          assert.equal(result.status, 'failed', mc.name)
          assert.match(result.reason, /PDF viewer did not finish loading/, mc.name)
          assert.match(result.reason, /nothing was sent to the print dialog/, mc.name)
          assert.ok(Date.now() - started < 3000, `${mc.name}: the wait is bounded`)
          assert.equal(state.printCalls.length, 0, `${mc.name}: no dialog without a viewer`)
          assert.equal(state.jsCalls.length, 0, `${mc.name}: no script ran in any frame`)
          assert.equal(state.windows[0].destroyed, true, mc.name)
          assert.equal(state.windows[0].listenerCount(), 1, `${mc.name}: viewer listeners detached`)
          assert.deepEqual(viewerCopies(), before, `${mc.name}: private copy removed`)
        }
        // No frame API at all (cannot confirm anything) is a refusal too.
        const bare = makeHost({ steps: [] })
        const BareWindow = bare.host.BrowserWindow
        class NoFrameWindow extends BareWindow {
          constructor(options) {
            super(options)
            Object.defineProperty(this.webContents, 'mainFrame', { value: undefined })
          }
        }
        const noFrame = await adapterFor({ ...bare.host, BrowserWindow: NoFrameWindow }, 40).print(request)
        assert.equal(noFrame.status, 'failed')
        assert.equal(bare.state.printCalls.length, 0)
      }

      check('adapter fails closed when the viewer process dies')
      {
        const { host, state } = makeHost({ steps: [{ frames: [BLANK], emit: true }, { gone: true }] })
        const result = await adapterFor(host, 5000).print(request)
        assert.equal(result.status, 'failed')
        assert.match(result.reason, /viewer stopped/)
        assert.equal(state.printCalls.length, 0)
        assert.equal(state.windows[0].destroyed, true)
      }

      // Shared assertions for a refusal: bounded, no dialog, window and private copy gone.
      const assertRefused = (label, result, { host, state }, startedAt, before, reason) => {
        assert.equal(result.status, 'failed', label)
        assert.match(result.reason, reason, label)
        assert.match(result.reason, /nothing was sent to the print dialog/, label)
        assert.equal(state.printCalls.length, 0, `${label}: no dialog`)
        assert.equal(state.windows[0].destroyed, true, `${label}: window destroyed`)
        assert.equal(state.windows[0].listenerCount(), 1, `${label}: viewer listeners detached`)
        assert.deepEqual(viewerCopies(), before, `${label}: private copy removed`)
        assert.ok(Date.now() - startedAt < 4000, `${label}: bounded`)
        void host
      }

      check('adapter waits for a delayed PDF load even though the viewer frame exists first')
      {
        const before = viewerCopies()
        const delay = 150
        const made = makeHost({ loadDelayMs: delay })
        const started = Date.now()
        const result = await adapterFor(made.host, 3000).print(request)
        assert.deepEqual(result, { status: 'submitted' })
        assert.ok(Date.now() - started >= delay - 5, 'the print waited for the load, not a fixed guess')
        assert.equal(made.state.printCalls.length, 1)
        const call = made.state.printCalls[0]
        assert.equal(call.viewerLoadedAtPrint, true, 'the viewer had loaded the document when print ran')
        assert.ok(made.state.jsCalls.length >= 2, 'the early loading state was observed and not acted on')
        assert.equal(call.jsCallsAtPrint, made.state.jsCalls.length, 'no probe is left running at print')
        assert.ok(call.bytes.equals(FIXTURE))
        assert.equal(call.options.silent, false)
        assert.deepEqual(viewerCopies(), before)

        // The probe is the module's constant script: no document, path or user bytes in it.
        const scripts = new Set(made.state.jsCalls.map((c) => c.code))
        assert.deepEqual([...scripts], [sys.PDF_VIEWER_PROBE_SCRIPT])
        assert.ok(!sys.PDF_VIEWER_PROBE_SCRIPT.includes('viewport'), 'the viewport getter is never read')
        assert.ok(!sys.PDF_VIEWER_PROBE_SCRIPT.includes('print-vector'))
        assert.ok(!sys.PDF_VIEWER_PROBE_SCRIPT.includes(made.state.windows[0].loadedUrl))
        assert.ok(made.state.jsCalls.every((c) => c.url === VIEWER_URL))

        // Property-style sweep of arrival times: never a print before the load.
        for (const lateMs of [0, 1, 20, 60]) {
          const m = makeHost({ loadDelayMs: lateMs })
          const r = await adapterFor(m.host, 3000).print(request)
          assert.equal(r.status, 'submitted', `late ${lateMs}`)
          assert.equal(m.state.printCalls[0].viewerLoadedAtPrint, true, `late ${lateMs}`)
        }
      }

      check('adapter refuses a filename-only viewer frame that never loads the document')
      {
        const before = viewerCopies()
        // Exactly what hidden Electron reported: complete page, loadProgress_ 0, 'loading', docLength_ 0, no embed.
        const made = makeHost({ loadDelayMs: 60_000 })
        const started = Date.now()
        const result = await adapterFor(made.host, 150).print(request)
        assertRefused('filename-only frame', result, made, started, before, /PDF viewer did not finish loading/)
        assert.match(result.reason, /still loading the document/)
        assert.ok(made.state.jsCalls.length >= 2, 'it kept checking until the bound')
        // Loaded but the embed is not attached yet: also not ready.
        const noEmbed = makeHost({ probe: () => probeJson({ embedType: null }) })
        const r2 = await adapterFor(noEmbed.host, 100).print(request)
        assertRefused('no embed', r2, noEmbed, Date.now(), before, /PDF viewer did not finish loading/)
        // Progress below 100 while still loading, document length already known.
        const partial = makeHost({ probe: () => probeJson({ loadState: 'loading', loadProgress: 40, docLength: 3, embedType: PDF_EMBED }) })
        const r3 = await adapterFor(partial.host, 100).print(request)
        assertRefused('partial progress', r3, partial, Date.now(), before, /PDF viewer did not finish loading/)
        // The viewer element does not exist yet and the page is still loading.
        const early = makeHost({ probe: () => JSON.stringify({ hasViewer: false, readyState: 'loading' }) })
        const r4 = await adapterFor(early.host, 100).print(request)
        assertRefused('viewer element not yet created', r4, early, Date.now(), before, /PDF viewer did not finish loading/)
      }

      check('adapter refuses an unknown viewer shape at once')
      {
        const before = viewerCopies()
        const shapes = [
          ['non-string reply', () => ({ loadState: 'success' })],
          ['undefined reply', () => undefined],
          ['not JSON', () => 'viewer ready'],
          ['JSON array', () => '[]'],
          ['JSON null', () => 'null'],
          ['oversized reply', () => `{"pad":"${'x'.repeat(5000)}"}`],
          ['no readyState', () => JSON.stringify({ hasViewer: true, loadState: 'success', loadProgress: 100, docLength: 3, embedType: PDF_EMBED })],
          ['probe script error', () => JSON.stringify({ hasViewer: 'error', readyState: 'complete' })],
          ['complete page without a pdf-viewer element', () => JSON.stringify({ hasViewer: false, readyState: 'complete' })],
          ['unknown loadState', () => probeJson({ loadState: 'weird' })],
          ['loadState of another type', () => probeJson({ loadState: 7 })],
          ['loadProgress as text', () => probeJson({ loadProgress: '100' })],
          ['success below 100 percent', () => probeJson({ loadProgress: 50 })],
          ['docLength as text', () => probeJson({ docLength: '3' })],
          ['fractional docLength', () => probeJson({ docLength: 2.5 })],
          ['negative docLength', () => probeJson({ docLength: -1 })],
          ['embed of another type', () => probeJson({ embedType: 'text/html' })],
          ['embed type not text', () => probeJson({ embedType: 7 })]
        ]
        for (const [name, probe] of shapes) {
          const made = makeHost({ probe })
          const started = Date.now()
          const result = await adapterFor(made.host, 5000).print(request)
          assertRefused(name, result, made, started, before, /did not recognize|not recognize/)
          assert.ok(Date.now() - started < 1500, `${name}: refused at once, not at the timeout`)
          assert.equal(made.state.jsCalls.length, 1, `${name}: one probe, no retry on an unknown shape`)
        }
        // A viewer reporting a load error refuses at once and says so.
        const failed = makeHost({ probe: () => probeJson({ loadState: 'failed', loadProgress: 0, docLength: 0, embedType: null }) })
        const startedF = Date.now()
        const rf = await adapterFor(failed.host, 5000).print(request)
        assertRefused('load error', rf, failed, startedF, before, /could not load the verified print copy/)
        assert.ok(Date.now() - startedF < 1500)
      }

      // Startup shapes the real viewer reports before it has initialized every field.
      // JSON drops undefined, so an unset field is simply absent from the reply.
      const FIRST_FRAME = JSON.stringify({ hasViewer: true, readyState: 'interactive', embedType: null })
      const sequenceProbe = (replies) => ({ index }) => replies[Math.min(index, replies.length - 1)]

      check('adapter accepts the observed hidden Electron startup transition and prints only once ready')
      {
        const before = viewerCopies()
        // Observed: interactive with nothing set, then complete + loading + 0 + 0 + no embed, then loaded.
        const made = makeHost({
          probe: sequenceProbe([FIRST_FRAME, LOADING_JSON, probeJson({ docLength: 2 })])
        })
        const result = await adapterFor(made.host, 3000).print({ ...request, pages: 2 })
        assert.deepEqual(result, { status: 'submitted' })
        assert.equal(made.state.jsCalls.length, 3, 'the two startup states were observed and not acted on')
        assert.equal(made.state.printCalls.length, 1)
        assert.equal(made.state.printCalls[0].jsCallsAtPrint, 3, 'the dialog opened only after the successful probe')
        assert.ok(made.state.printCalls[0].bytes.equals(FIXTURE))
        assert.equal(made.state.printCalls[0].options.silent, false)
        assert.equal(made.state.windows[0].destroyed, true)
        assert.deepEqual(viewerCopies(), before)
      }

      check('adapter treats every partial startup state as pending until the document-specific success')
      {
        const before = viewerCopies()
        const partials = [
          ['nothing set', FIRST_FRAME],
          ['loadState only', probeJson({ loadProgress: undefined, docLength: undefined, embedType: null, loadState: 'loading' })],
          ['loading with progress', probeJson({ loadState: 'loading', loadProgress: 30, docLength: undefined, embedType: null })],
          ['success without progress', probeJson({ loadProgress: undefined, docLength: undefined, embedType: null })],
          ['success and progress without page count', probeJson({ docLength: undefined, embedType: null })],
          ['success, progress and count without embed', probeJson({ embedType: null })],
          ['null fields', probeJson({ loadState: null, loadProgress: null, docLength: null })],
          ['page not complete yet', probeJson({ readyState: 'interactive' })]
        ]
        for (const [name, partial] of partials) {
          const made = makeHost({ probe: sequenceProbe([partial, partial, probeJson()]) })
          const result = await adapterFor(made.host, 3000).print(request)
          assert.deepEqual(result, { status: 'submitted' }, name)
          assert.equal(made.state.jsCalls.length, 3, `${name}: kept polling until success`)
          assert.equal(made.state.printCalls[0].jsCallsAtPrint, 3, `${name}: no print before success`)
        }
        // A count mismatch is still refused once the viewer actually reports success.
        const mismatch = makeHost({ probe: sequenceProbe([FIRST_FRAME, LOADING_JSON, probeJson({ docLength: 2 })]) })
        const started = Date.now()
        const refused = await adapterFor(mismatch.host, 5000).print(request)
        assertRefused('mismatch after startup', refused, mismatch, started, before, /loaded 2 page\(s\) but 3 were expected/)
        assert.equal(mismatch.state.jsCalls.length, 3)
        // A viewer failure is refused at once even with other fields unset.
        const failedEarly = makeHost({ probe: () => JSON.stringify({ hasViewer: true, readyState: 'interactive', loadState: 'failed' }) })
        const startedF = Date.now()
        const rf = await adapterFor(failedEarly.host, 5000).print(request)
        assertRefused('failed with unset fields', rf, failedEarly, startedF, before, /could not load the verified print copy/)
        assert.equal(failedEarly.state.jsCalls.length, 1)
        assert.ok(Date.now() - startedF < 1500)
      }

      check('adapter fails closed at the deadline when the viewer never initializes')
      {
        const before = viewerCopies()
        const never = [
          ['nothing ever set', FIRST_FRAME],
          ['success never reports progress', probeJson({ loadProgress: undefined, docLength: undefined, embedType: null })],
          ['success never reports a page count', probeJson({ docLength: undefined })],
          ['loading forever', LOADING_JSON]
        ]
        for (const [name, shape] of never) {
          const made = makeHost({ probe: () => shape })
          const started = Date.now()
          const result = await adapterFor(made.host, 120).print(request)
          assertRefused(name, result, made, started, before, /PDF viewer did not finish loading/)
          assert.ok(made.state.jsCalls.length >= 2, `${name}: polled inside the deadline`)
          assert.ok(Date.now() - started < 1500, `${name}: stopped at the deadline`)
        }
      }

      check('adapter waits for a delayed successful one-page document through startup states')
      {
        const before = viewerCopies()
        const delay = 120
        const made = makeHost({
          loadDelayMs: delay,
          probe: ({ index, loaded }) => (loaded ? probeJson({ docLength: 1 }) : index === 0 ? FIRST_FRAME : LOADING_JSON)
        })
        const started = Date.now()
        const result = await adapterFor(made.host, 3000).print({ ...request, pages: 1 })
        assert.deepEqual(result, { status: 'submitted' })
        assert.ok(Date.now() - started >= delay - 5, 'the print waited for the document, not a fixed guess')
        assert.equal(made.state.printCalls.length, 1)
        assert.equal(made.state.printCalls[0].viewerLoadedAtPrint, true)
        assert.ok(made.state.jsCalls.length >= 3)
        assert.equal(made.state.printCalls[0].jsCallsAtPrint, made.state.jsCalls.length)
        assert.deepEqual(viewerCopies(), before)
      }

      check('adapter refuses when the loaded page count is not the expected page count')
      {
        const before = viewerCopies()
        for (const docLength of [0, 1, 2, 4, 500]) {
          const made = makeHost({ probe: () => probeJson({ docLength }) })
          const started = Date.now()
          const result = await adapterFor(made.host, 5000).print(request)
          assertRefused(`docLength ${docLength}`, result, made, started, before, new RegExp(`loaded ${docLength} page\\(s\\) but 3 were expected`))
          assert.ok(Date.now() - started < 1500, `docLength ${docLength}: refused at once`)
        }
        // The same viewer is accepted when the expected count matches (the count comes from the request).
        const two = makeHost({ probe: () => probeJson({ docLength: 2 }) })
        const ok = await adapterFor(two.host).print({ ...request, pages: 2 })
        assert.deepEqual(ok, { status: 'submitted' })
        // A request with no usable page count never opens a window.
        for (const pages of [0, -1, 1.5, Number.NaN, undefined]) {
          const none = makeHost()
          const r = await adapterFor(none.host).print({ ...request, pages })
          assert.equal(r.status, 'failed')
          assert.equal(none.state.windows.length, 0)
        }
      }

      check('adapter bounds script failures and hangs, then refuses')
      {
        const before = viewerCopies()
        // Always rejects.
        const rejects = makeHost({ probe: () => Promise.reject(new Error('Script failed to execute')) })
        let started = Date.now()
        let result = await adapterFor(rejects.host, 120).print(request)
        assertRefused('always rejects', result, rejects, started, before, /PDF viewer did not finish loading/)
        assert.match(result.reason, /could not run the readiness check/)
        assert.ok(rejects.state.jsCalls.length >= 2, 'failures are retried inside the bound')
        // Throws synchronously inside the call.
        const throwsNow = makeHost({
          probe: () => {
            throw new Error('Frame was disposed')
          }
        })
        started = Date.now()
        result = await adapterFor(throwsNow.host, 80).print(request)
        assertRefused('throws', result, throwsNow, started, before, /PDF viewer did not finish loading/)
        // Never answers. The call itself is bounded by the remaining time.
        const hangs = makeHost({ probe: () => new Promise(() => undefined) })
        started = Date.now()
        result = await adapterFor(hangs.host, 120).print(request)
        assertRefused('hangs', result, hangs, started, before, /PDF viewer did not finish loading/)
        assert.ok(Date.now() - started < 1500, 'a hung call cannot outlast the bound')
        assert.equal(hangs.state.jsCalls.length, 1)
        // Recovers after transient failures: still prints, and only once the viewer is loaded.
        const flaky = makeHost({
          probe: ({ index, loaded }) => {
            if (index < 2) throw new Error('Frame is not ready')
            return loaded ? probeJson() : LOADING_JSON
          }
        })
        result = await adapterFor(flaky.host, 3000).print(request)
        assert.deepEqual(result, { status: 'submitted' })
        assert.equal(flaky.state.printCalls.length, 1)
        assert.ok(flaky.state.jsCalls.length >= 3)
        // Zero budget: no wait at all, so it refuses instead of waiting or printing.
        const zero = makeHost({ loadDelayMs: 60_000 })
        result = await adapterFor(zero.host, 0).print(request)
        assert.equal(result.status, 'failed')
        assert.equal(zero.state.printCalls.length, 0)
      }

      check('adapter runs script only in the one trusted viewer frame bound to the print copy')
      {
        const before = viewerCopies()
        const LOOKALIKES = [
          ['another extension id', 'chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/index.html'],
          ['trusted id, another page', 'chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/other.html'],
          ['trusted id as a path prefix', 'chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/index.html/../x.html'],
          ['userinfo trick', 'chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai@evil.example/index.html'],
          ['trusted id with a port', 'chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai:8080/index.html'],
          ['https frame', 'https://mhjfbmdgcfjbbpaeojofohoefgiehjai/index.html'],
          ['untrusted scheme', 'chrome-untrusted://mhjfbmdgcfjbbpaeojofohoefgiehjai/index.html'],
          ['blank', BLANK]
        ]
        for (const [name, url] of LOOKALIKES) {
          const made = makeHost({ steps: [{ frames: [url, 'https://example.com/ad.html'], emit: true }] })
          const started = Date.now()
          const result = await adapterFor(made.host, 60).print(request)
          assertRefused(`lookalike: ${name}`, result, made, started, before, /PDF viewer did not finish loading/)
          assert.equal(made.state.jsCalls.length, 0, `lookalike ${name}: no script ran`)
        }

        // Real viewer URLs carry the document address in the query; that is accepted.
        const withQuery = makeHost({ steps: [{ frames: [`${VIEWER_URL}?file%3D1`], emit: true }] })
        assert.deepEqual(await adapterFor(withQuery.host).print(request), { status: 'submitted' })

        // A viewer-looking frame that is not a direct child of the print copy is never used.
        const nested = makeHost({ steps: [{ frames: [{ url: 'https://example.com/ad.html', children: [VIEWER_URL] }], emit: true }] })
        let started = Date.now()
        let result = await adapterFor(nested.host, 60).print(request)
        assertRefused('nested viewer lookalike', result, nested, started, before, /PDF viewer did not finish loading/)
        assert.equal(nested.state.jsCalls.length, 0)

        // Two viewer frames: ambiguous, refuse without running anything.
        const twin = makeHost({ steps: [{ frames: [VIEWER_URL, `${VIEWER_URL}?second`], emit: true }] })
        started = Date.now()
        result = await adapterFor(twin.host, 5000).print(request)
        assertRefused('two viewer frames', result, twin, started, before, /not recognize/)
        assert.equal(twin.state.jsCalls.length, 0)
        assert.ok(Date.now() - started < 1500)

        // The viewer's parent is not the print copy.
        const wrongParent = makeHost({ steps: [{ frames: [{ url: VIEWER_URL, parentUrl: 'file:///elsewhere/other.pdf' }], emit: true }] })
        started = Date.now()
        result = await adapterFor(wrongParent.host, 5000).print(request)
        assertRefused('parent is another document', result, wrongParent, started, before, /not recognize/)
        assert.equal(wrongParent.state.jsCalls.length, 0)

        // The viewer frame cannot run script at all.
        const noJs = makeHost({ steps: [{ frames: [{ url: VIEWER_URL, noJs: true }], emit: true }] })
        started = Date.now()
        result = await adapterFor(noJs.host, 5000).print(request)
        assertRefused('no executeJavaScript', result, noJs, started, before, /not recognize/)

        // The top frame is another document: the viewer frame under it is not trusted.
        const otherMain = makeHost({ steps: [{ main: 'file:///elsewhere/other.pdf', frames: [VIEWER_URL], emit: true }] })
        started = Date.now()
        result = await adapterFor(otherMain.host, 60).print(request)
        assertRefused('top frame is another document', result, otherMain, started, before, /PDF viewer did not finish loading/)
        assert.equal(otherMain.state.jsCalls.length, 0)

        // The frame set changes while the probe is in flight: the stale reply is not trusted.
        let swap = null
        let generation = 0
        const replaced = makeHost({
          steps: [{ frames: [VIEWER_URL], emit: true }],
          onConstruct: (w) => {
            // Every probe replaces the viewer frame with a new one before its reply is judged.
            swap = () => {
              generation += 1
              w.childFrames = [`${VIEWER_URL}?replaced${generation}`]
            }
          },
          probe: () => {
            swap?.()
            return probeJson()
          }
        })
        started = Date.now()
        result = await adapterFor(replaced.host, 80).print(request)
        assertRefused('frame replaced mid-probe', result, replaced, started, before, /PDF viewer did not finish loading/)
        assert.match(result.reason, /changed while it was checked/)
      }

      check('adapter refuses when the render process dies during the probe')
      {
        const before = viewerCopies()
        let win
        const made = makeHost({
          onConstruct: (w) => {
            win = w
          },
          probe: () => {
            win.emit('render-process-gone', { reason: 'crashed' })
            return probeJson()
          }
        })
        const started = Date.now()
        const result = await adapterFor(made.host, 5000).print(request)
        assertRefused('crash during probe', result, made, started, before, /viewer stopped/)
      }

      check('adapter cancellation after the viewer is ready leaves nothing behind')
      {
        const before = viewerCopies()
        const { host, state } = makeHost({
          printResult: { success: false, failureReason: 'Print job canceled' },
          steps: [{ frames: [BLANK], emit: true }, { frames: [BLANK, VIEWER_URL], emit: true }]
        })
        const result = await adapterFor(host).print(request)
        assert.deepEqual(result, { status: 'cancelled' })
        assert.equal(state.printCalls.length, 1)
        assert.equal(state.printCalls[0].options.silent, false)
        assert.ok(state.printCalls[0].framesAtPrint.includes(VIEWER_URL))
        assert.equal(state.windows[0].destroyed, true)
        assert.deepEqual(viewerCopies(), before)
      }

      check('adapter prints the verified bytes even if the pathname changes after the hash')
      {
        const swapDir = path.join(workDir, 'adapter-swap')
        mkdirSync(swapDir, { recursive: true })
        const original = path.join(swapDir, 'print-vector.pdf')
        writeFileSync(original, FIXTURE)
        const swapRequest = { pdfPath: original, sha256: FIXTURE_SHA, pages: 3 }
        const tampered = Buffer.concat([FIXTURE, Buffer.from('\n% swapped after the hash\n')])
        const decoy = path.join(swapDir, 'decoy.pdf')
        // The BrowserWindow is constructed after the bytes were hashed and copied.
        // Swap the pathname there: replace the file, then point it at a symlink.
        const swapPathname = () => {
          rmSync(original, { force: true })
          writeFileSync(decoy, tampered)
          if (process.platform === 'win32') writeFileSync(original, tampered)
          else symlinkSync(decoy, original)
        }
        const { host, state } = makeHost({ onConstruct: swapPathname })
        const result = await adapterFor(host).print(swapRequest)
        assert.deepEqual(result, { status: 'submitted' })
        assert.equal(state.printCalls.length, 1)
        const call = state.printCalls[0]
        assert.ok(readFileSync(original).equals(tampered), 'the swap really happened')
        assert.ok(call.bytes.equals(FIXTURE), 'the window still loaded the verified bytes')
        assert.equal(sha256(call.bytes), FIXTURE_SHA)
        assert.notEqual(fileURLToPath(call.url), original)
        assert.equal(verdict(state.sessions[0], pathToFileURL(original).href), false)
      }

      check('adapter refuses when the spool is swapped before it is read')
      {
        const swapDir = path.join(workDir, 'adapter-swap-early')
        mkdirSync(swapDir, { recursive: true })
        const early = path.join(swapDir, 'print-vector.pdf')
        writeFileSync(early, Buffer.concat([FIXTURE, Buffer.from('\n% different\n')]))
        const { host, state } = makeHost()
        const result = await adapterFor(host).print({ pdfPath: early, sha256: FIXTURE_SHA, pages: 3 })
        assert.equal(result.status, 'failed')
        assert.equal(state.windows.length, 0)
      }

      // PRINT-2: a private copy that cannot be removed is reported, kept and retried.
      // The removal seam either rejects or returns without removing; the disk decides.
      const privateCopyRig = (mode) => {
        const rig = { failing: true, log: [] }
        rig.remove = async (folder) => {
          rig.log.push(folder)
          if (rig.failing && mode === 'rejects') throw new Error('EBUSY: simulated locked private copy')
          if (rig.failing) return
          rmSync(folder, { recursive: true, force: true })
        }
        return rig
      }
      const newCopies = (before) => viewerCopies().filter((n) => !before.includes(n)).map((n) => path.join(tmpdir(), n))
      const CLEANUP_WARNING = /temporary print file could not be removed/

      check('failed private copy removal is reported on every outcome, with and without a spool failure, then recovers')
      {
        const copyCases = [
          { name: 'submitted', host: {}, outcome: 'printed', printed: true, reason: /sent unchanged to the built-in PDF viewer/ },
          {
            name: 'cancelled in dialog',
            host: { printResult: { success: false, failureReason: 'cancelled' } },
            outcome: 'cancelled',
            printed: false,
            reason: /dialog was cancelled/
          },
          {
            name: 'failed in dialog',
            host: { printResult: { success: false, failureReason: 'Printer offline' } },
            outcome: 'failed',
            printed: false,
            reason: /Printer offline/
          },
          { name: 'viewer refusal', host: { probe: () => 'viewer ready' }, outcome: 'failed', printed: false, reason: /not recognize/ }
        ]
        for (const cc of copyCases) {
          for (const mode of ['rejects', 'leaves folder']) {
            for (const spoolFails of [false, true]) {
              const label = `${cc.name}, copy removal ${mode}${spoolFails ? ', spool removal fails too' : ''}`
              const before = viewerCopies()
              const rig = privateCopyRig(mode)
              const { host } = makeHost(cc.host)
              const adapter = sys.createElectronPdfPrintAdapter({
                electron: host,
                platform: 'darwin',
                viewerReadyTimeoutMs: 2000,
                viewerPollMs: 5,
                removeCopy: rig.remove
              })
              let spoolFailing = spoolFails
              const h = setup({
                adapter,
                removeFolder: async (folder) => {
                  if (spoolFailing) throw new Error('EBUSY: simulated locked spool')
                  rmSync(folder, { recursive: true, force: true })
                }
              })
              const ev = makeFakeEvent(91)
              const prepared = await h.prepare(ev)
              const spoolFolder = path.dirname(h.exportedPaths[0])
              const result = await h.execute(ev, { spoolId: prepared.spoolId, action: 'system_print' })

              // The outcome is reported on its own; the cleanup never rewrites it.
              assert.equal(result.outcome, cc.outcome, label)
              assert.equal(result.printed, cc.printed, label)
              assert.match(result.reason, cc.reason, label)
              assert.equal(result.cleanedUp, false, `${label}: both removals must succeed for cleanedUp`)
              // The person is warned with fixed text, never a path.
              assert.match(result.reason, CLEANUP_WARNING, label)
              assert.ok(!result.reason.includes(tmpdir()) && !/ledgerpdf/.test(result.reason), `${label}: no path in the warning`)
              assert.ok(!/Scheduled on close/.test(result.reason), label)
              // Both removals were attempted: the spool is gone unless its own removal failed.
              const copies = newCopies(before)
              assert.equal(copies.length, 1, `${label}: the private copy is still there`)
              assert.equal(existsSync(spoolFolder), spoolFails, label)
              assert.equal(h.mod.pendingPrintSpoolCount(), spoolFails ? 1 : 0, label)
              assert.equal(adapter.pendingPrivateCopies(), 1, label)
              assert.equal(h.mod.pendingPrivateCopyCount(), 1, label)
              assert.ok(rig.log.length >= 1, `${label}: the copy removal was attempted`)

              // A retry while the removals still fail does not claim success.
              await h.mod.cleanupPendingPrintSpools()
              assert.equal(adapter.pendingPrivateCopies(), 1, `${label}: still tracked after a failed retry`)
              assert.equal(existsSync(copies[0]), true, label)
              assert.equal(h.mod.pendingPrintSpoolCount(), spoolFails ? 1 : 0, label)

              // Actual recovery: through cleanup, or through a committed quit.
              rig.failing = false
              spoolFailing = false
              if (mode === 'rejects') {
                await h.mod.cleanupPendingPrintSpools()
              } else {
                await h.quit()
              }
              assert.equal(adapter.pendingPrivateCopies(), 0, label)
              assert.equal(h.mod.pendingPrivateCopyCount(), 0, label)
              assert.equal(h.mod.pendingPrintSpoolCount(), 0, label)
              assert.equal(existsSync(copies[0]), false, `${label}: the private copy is gone after recovery`)
              assert.equal(existsSync(spoolFolder), false, label)
              assert.deepEqual(viewerCopies(), before, label)
            }
          }
        }
      }

      check('private copy removal succeeds: no warning and cleanedUp is true only with the spool removed')
      {
        const before = viewerCopies()
        const { host } = makeHost()
        const adapter = sys.createElectronPdfPrintAdapter({ electron: host, platform: 'darwin', viewerReadyTimeoutMs: 2000, viewerPollMs: 5 })
        const h = setup({ adapter })
        const ev = makeFakeEvent(92)
        const prepared = await h.prepare(ev)
        const result = await h.execute(ev, { spoolId: prepared.spoolId, action: 'system_print' })
        assert.equal(result.outcome, 'printed')
        assert.equal(result.cleanedUp, true)
        assert.ok(!CLEANUP_WARNING.test(result.reason))
        assert.equal(adapter.pendingPrivateCopies(), 0)
        assert.deepEqual(viewerCopies(), before)
      }

      check('cancel before the dialog warns when the spool removal fails')
      {
        let failing = true
        const adapter = makeAdapter()
        const h = setup({
          adapter,
          removeFolder: async (folder) => {
            if (failing) throw new Error('EBUSY: simulated locked spool')
            rmSync(folder, { recursive: true, force: true })
          }
        })
        const ev = makeFakeEvent(93)
        const prepared = await h.prepare(ev)
        const result = await h.execute(ev, { spoolId: prepared.spoolId, action: 'cancel' })
        assert.equal(result.outcome, 'cancelled')
        assert.equal(result.cleanedUp, false)
        assert.match(result.reason, /Print cancelled/)
        assert.match(result.reason, CLEANUP_WARNING)
        assert.ok(!result.reason.includes(tmpdir()))
        failing = false
        await h.mod.cleanupPendingPrintSpools()
        assert.equal(h.mod.pendingPrintSpoolCount(), 0)
      }

      check('private copy retry never touches a copy that is still in use')
      {
        const before = viewerCopies()
        const rig = privateCopyRig('rejects')
        let hook = null
        const made = makeHost({
          probe: async () => {
            if (hook) await hook()
            return probeJson()
          }
        })
        const adapter = sys.createElectronPdfPrintAdapter({
          electron: made.host,
          platform: 'darwin',
          viewerReadyTimeoutMs: 2000,
          viewerPollMs: 5,
          removeCopy: rig.remove
        })
        const first = await adapter.print(request)
        assert.deepEqual(first, { status: 'submitted', privateCopyRemoved: false })
        const [folderA] = newCopies(before)
        assert.ok(folderA)
        assert.equal(adapter.pendingPrivateCopies(), 1)
        rig.failing = false

        // A second print is open (its copy in use) when the retry runs.
        let snapshot = null
        hook = async () => {
          const folderB = path.dirname(fileURLToPath(made.state.windows.at(-1).loadedUrl))
          assert.notEqual(folderB, folderA)
          const settled = await adapter.cleanupLeftovers()
          snapshot = { settled, log: [...rig.log], bExists: existsSync(folderB), aExists: existsSync(folderA), folderB }
        }
        const second = await adapter.print(request)
        assert.deepEqual(second, { status: 'submitted' })
        assert.ok(snapshot, 'the retry ran while the second print was open')
        assert.equal(snapshot.settled, true, 'the earlier leftover was removed by the retry')
        assert.equal(snapshot.aExists, false)
        assert.equal(snapshot.bExists, true, 'the copy in use was not removed')
        assert.ok(snapshot.log.every((f) => f === folderA), 'the retry only attempted the leftover, not the copy in use')
        assert.ok(rig.log.includes(snapshot.folderB), 'the copy in use is removed by its own print once finished')
        assert.equal(adapter.pendingPrivateCopies(), 0)
        assert.deepEqual(viewerCopies(), before)
      }

      check('private copy retry never deletes an unrelated replacement')
      {
        for (const kind of ['folder', 'symlink', 'file']) {
          if (kind === 'symlink' && process.platform === 'win32') continue
          const before = viewerCopies()
          const rig = privateCopyRig('rejects')
          const { host } = makeHost()
          const adapter = sys.createElectronPdfPrintAdapter({
            electron: host,
            platform: 'darwin',
            viewerReadyTimeoutMs: 2000,
            viewerPollMs: 5,
            removeCopy: rig.remove
          })
          const result = await adapter.print(request)
          assert.deepEqual(result, { status: 'submitted', privateCopyRemoved: false }, kind)
          const [folderA] = newCopies(before)
          const attempts = rig.log.length
          rig.failing = false
          const decoy = path.join(workDir, `replacement-decoy-${kind}`)
          let keep
          if (kind === 'file') {
            // Our copy file is moved aside (so the new file cannot reuse its identity) and another file takes its name.
            renameSync(path.join(folderA, 'print-vector.pdf'), path.join(folderA, 'original.bin'))
            keep = path.join(folderA, 'print-vector.pdf')
            writeFileSync(keep, 'unrelated')
          } else {
            renameSync(folderA, `${folderA}.moved`)
            if (kind === 'folder') {
              mkdirSync(folderA, { mode: 0o700 })
              keep = path.join(folderA, 'keep.txt')
            } else {
              mkdirSync(decoy, { recursive: true })
              symlinkSync(decoy, folderA)
              keep = path.join(decoy, 'keep.txt')
            }
            writeFileSync(keep, 'unrelated')
          }
          const settled = await adapter.cleanupLeftovers()
          assert.equal(rig.log.length, attempts, `${kind}: no removal was attempted on something this adapter did not create`)
          assert.equal(readFileSync(keep, 'utf8'), 'unrelated', `${kind}: the replacement is untouched`)
          // A changed identity never counts as cleaned up: our copy (moved aside, or
          // under another name) may still be on disk, so it stays reported and tracked.
          assert.equal(settled, false, `${kind}: a changed identity is never reported as removed`)
          assert.equal(adapter.pendingPrivateCopies(), 1, `${kind}: still tracked`)
          if (kind === 'file') {
            assert.equal(existsSync(path.join(folderA, 'original.bin')), true, 'our copy is still there, not removed or hidden')
          } else {
            assert.equal(existsSync(path.join(`${folderA}.moved`, 'print-vector.pdf')), true, `${kind}: our copy is still there`)
          }
          for (const leftover of [folderA, `${folderA}.moved`, decoy]) rmSync(leftover, { recursive: true, force: true })
          assert.deepEqual(viewerCopies(), before, kind)
          assert.equal(await adapter.cleanupLeftovers(), true)
          assert.equal(adapter.pendingPrivateCopies(), 0)
        }
      }
    }

    // 11. Static guard: the system print path has no shell, external program or raster fallback.
    {
      check('static source guard')
      const strip = (text) => text.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')
      const systemSrc = strip(readFileSync(printSystemTsPath, 'utf8'))
      const printSrc = strip(readFileSync(printTsPath, 'utf8'))
      for (const forbidden of ['child_process', 'execFile', 'spawn', 'shell.', 'openPath', 'page_export', 'print.html', 'silent: true']) {
        assert.equal(systemSrc.includes(forbidden), false, `print-system.ts must not contain ${forbidden}`)
      }
      // Script execution is allowed in exactly one place: the constant probe, run on the validated viewer frame.
      assert.equal(systemSrc.match(/\.executeJavaScript[!?]?\(/g)?.length, 1, 'one executeJavaScript call site')
      assert.ok(systemSrc.includes('frame.executeJavaScript!(PDF_VIEWER_PROBE_SCRIPT)'), 'only the constant probe is executed, on a frame')
      for (const forbidden of ['wc.executeJavaScript', 'webContents.executeJavaScript', 'win.executeJavaScript', 'insertCSS', 'eval(', 'new Function', 'loadURL(`']) {
        assert.equal(systemSrc.includes(forbidden), false, `print-system.ts must not contain ${forbidden}`)
      }
      const probeSource = systemSrc.slice(systemSrc.indexOf('PDF_VIEWER_PROBE_SCRIPT = `'), systemSrc.indexOf('})()`') + 5)
      assert.ok(probeSource.length > 100, 'the probe constant was located')
      assert.equal(probeSource.includes('${'), false, 'the probe has no interpolation')
      assert.equal(/\bviewport\b/.test(probeSource), false, 'the probe never reads the viewport')
      for (const forbidden of ['page_export', 'print.html', 'shell.', 'openPath', "format: 'png'", 'silent: true']) {
        assert.equal(printSrc.includes(forbidden), false, `print.ts must not contain ${forbidden}`)
      }
      assert.equal(/silent:\s*false/.test(systemSrc), true)
      // The private copy removal is never swallowed, and the screen never promises a cleanup nothing schedules.
      assert.equal(/\brm\([^)]*\)\.catch\(\(\) => undefined\)/.test(systemSrc), false, 'no swallowed removal in print-system.ts')
      const uiSrc = readFileSync(path.join(root, 'src', 'renderer', 'src', 'components', 'PrintPreflightWorkspace.tsx'), 'utf8')
      assert.equal(uiSrc.includes('Scheduled on close'), false, 'no false cleanup assurance in the print screen')
    }
  } finally {
    if (prevShow !== undefined) process.env.WPT_DEV_SHOW_WINDOW = prevShow
    if (prevUser !== undefined) process.env.WPT_DEV_USERDATA = prevUser
  }

  const leaked = listPrintTempDirs().filter((n) => !beforeTempDirs.has(n))
  assert.deepEqual(leaked, [], `Leaked print temp dirs: ${leaked.join(', ')}`)
  console.log(JSON.stringify({ ok: true, checks, leakedTempDirs: 0, systemPrinterCalls: 0, rasterExports: 0 }))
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
