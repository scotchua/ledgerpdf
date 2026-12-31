import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import Module, { createRequire } from 'node:module'

// Headless regression for the committed-quit lifecycle (PRINT-QUIT).
//
// app/src/main/quit-cleanup.ts is the exact handler index.ts registers on
// `will-quit`; print.ts supplies the print cleanup it calls. Both are bundled
// in memory against a mock Electron module and driven through an Electron-like
// app (quit() emits before-quit, and will-quit only if the quit was not
// cancelled; the process exits only when no will-quit listener prevented it).
// No window, dialog, printer, shell or network is ever touched.
const require = createRequire(import.meta.url)
const esbuild = require('esbuild')

const root = path.resolve(import.meta.dirname, '..')
const printTsPath = path.join(root, 'src', 'main', 'print.ts')
const quitTsPath = path.join(root, 'src', 'main', 'quit-cleanup.ts')
const indexTsPath = path.join(root, 'src', 'main', 'index.ts')
const workDir = mkdtempSync(path.join(tmpdir(), 'lpdf-verify-quit-cleanup-'))
const sha256 = (bytes) => createHash('sha256').update(bytes).digest('hex')
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const PDF = Buffer.from('%PDF-1.7\n% quit lifecycle fixture\n%%EOF\n', 'latin1')

const handlers = new Map()
const fakeElectron = {
  BrowserWindow: class {
    constructor() {
      throw new Error('A real BrowserWindow must never be constructed by these tests.')
    }
  },
  session: undefined,
  ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) }
}
const origLoad = Module._load
Module._load = function patched(request, parent, isMain) {
  if (request === 'electron') return fakeElectron
  return origLoad.call(this, request, parent, isMain)
}

const bundles = new Map()
function loadModule(entry) {
  if (!bundles.has(entry)) {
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
    bundles.set(entry, built.outputFiles[0].text)
  }
  const mod = new Module(entry)
  mod.filename = entry
  mod.paths = Module._nodeModulePaths(path.dirname(entry))
  mod._compile(bundles.get(entry), entry)
  return mod.exports
}

/** Electron-like app. quit() => before-quit, then will-quit unless cancelled; exits unless prevented. */
function makeApp({ cancel = false } = {}) {
  const listeners = new Map()
  const app = {
    quitCalls: 0,
    willQuitEvents: 0,
    prevented: 0,
    exited: false,
    cancel,
    on(event, fn) {
      if (!listeners.has(event)) listeners.set(event, [])
      listeners.get(event).push(fn)
    },
    registered: () => [...listeners.keys()],
    quit() {
      app.quitCalls += 1
      for (const fn of listeners.get('before-quit') ?? []) fn({ preventDefault() {} })
      if (app.cancel) return // the person chose "Keep editing"
      app.willQuitEvents += 1
      let prevented = false
      for (const fn of listeners.get('will-quit') ?? []) {
        fn({
          preventDefault() {
            prevented = true
          }
        })
      }
      if (prevented) app.prevented += 1
      else app.exited = true
    }
  }
  return app
}

async function waitExit(app, label, ms = 5000) {
  const deadline = Date.now() + ms
  while (!app.exited && Date.now() < deadline) await sleep(2)
  assert.equal(app.exited, true, `${label}: the process exits`)
}

function makeEvent(id = 1) {
  return { sender: { id, once() {} } }
}

/** A fresh print module with a mock engine and a spool folder under the system temp dir. */
function makePrint({ adapter, removeFolder } = {}) {
  handlers.clear()
  const mod = loadModule(printTsPath)
  const exported = []
  mod.registerPrintIpc({
    assertTrusted: () => undefined,
    assertSourcesAllowed: () => undefined,
    systemPrint: adapter ?? mockAdapter(),
    ...(removeFolder ? { removeFolder } : {}),
    runEngine: async (cmd) => {
      if (cmd.cmd === 'export') {
        writeFileSync(cmd.binder.output, PDF)
        exported.push(cmd.binder.output)
        return { ok: true, result: { pages: 1 } }
      }
      if (cmd.cmd === 'print_preflight') {
        return { ok: true, result: { source_sha256: sha256(readFileSync(cmd.path)), pageCount: 1, vectorReady: true } }
      }
      if (cmd.cmd === 'verify_vector_spool') {
        return {
          ok: true,
          result: {
            spool_sha256: sha256(readFileSync(cmd.path)),
            pageCount: 1,
            vectorPages: [1],
            rasterWrappedPages: [],
            isVectorPreserved: true
          }
        }
      }
      throw new Error(`Unexpected engine command: ${cmd.cmd}`)
    }
  })
  const mine = new Map(handlers)
  return {
    mod,
    exported,
    prepare: (ev) => mine.get('print:preflight_prepare')(ev, { sources: {} }),
    execute: (ev, req) => mine.get('print:execute')(ev, req)
  }
}

function mockAdapter(behavior = async () => ({ status: 'submitted' })) {
  return { id: 'mock', isAvailable: () => ({ available: true }), print: (req) => behavior(req) }
}

/** The exact registration index.ts performs, with spies on the binder side. */
function wire(app, print, { binders = [], timeoutMs = 3000, saves = [], saveTimeoutMs, releaseBinder, cleanupPrint } = {}) {
  const quit = loadModule(quitTsPath)
  const calls = { release: [], cleanupPrint: 0, startAgain: [] }
  calls.handler = quit.registerQuitCleanup(app, {
    openBinders: () => binders,
    releaseBinder: async (binder) => {
      calls.release.push(binder)
      if (releaseBinder) await releaseBinder(binder)
    },
    hasPrintWork: () => print.mod.pendingPrintSpoolCount() > 0 || print.mod.pendingPrivateCopyCount() > 0,
    cleanupPrint: async () => {
      calls.cleanupPrint += 1
      await (cleanupPrint ?? print.mod.cleanupPendingPrintSpools)()
    },
    startAgain: (file) => calls.startAgain.push(file),
    savesInProgress: () => saves,
    timeoutMs,
    ...(saveTimeoutMs ? { saveTimeoutMs } : {})
  })
  return calls
}

const tempDirs = () => new Set(readdirSync(tmpdir()).filter((n) => n.startsWith('ledgerpdf-print-')))
let checks = 0
const check = (label) => {
  checks += 1
  console.log(`- ${label}`)
}

async function main() {
  const beforeTemp = tempDirs()

  check('print only: the quit is held until print-vector.pdf is gone')
  {
    const print = makePrint()
    await print.prepare(makeEvent())
    const file = print.exported[0]
    assert.equal(existsSync(file), true)
    const app = makeApp()
    const calls = wire(app, print)
    app.quit()
    assert.equal(app.exited, false, 'held on the first will-quit')
    await waitExit(app, 'print only')
    assert.equal(existsSync(file), false, 'the file is gone by the time the process exits')
    assert.equal(existsSync(path.dirname(file)), false)
    assert.equal(print.mod.pendingPrintSpoolCount(), 0)
    assert.deepEqual(calls.release, [])
    assert.equal(calls.cleanupPrint, 1)
    assert.equal(app.quitCalls, 2, 'one hold and one committed re-quit, no competing hook')
    assert.equal(app.prevented, 1)
    assert.deepEqual(app.registered(), ['will-quit'], 'the only quit hook is the one will-quit wait')
  }

  check('binder only: print cleanup is not started and the binder safeguards still run')
  {
    const print = makePrint()
    const app = makeApp()
    const calls = wire(app, print, { binders: ['/tmp/a.binder', '/tmp/b.binder'] })
    app.quit()
    assert.equal(app.exited, false)
    await waitExit(app, 'binder only')
    assert.deepEqual(calls.release, ['/tmp/a.binder', '/tmp/b.binder'])
    assert.equal(calls.cleanupPrint, 0)
    assert.equal(app.quitCalls, 2)
  }

  check('both: one coordinated wait covers the binder release and the print removal')
  {
    const print = makePrint()
    await print.prepare(makeEvent())
    const file = print.exported[0]
    const app = makeApp()
    let released = false
    const calls = wire(app, print, {
      binders: ['/tmp/a.binder'],
      releaseBinder: async () => {
        await sleep(60)
        released = true
      }
    })
    app.quit()
    await sleep(15)
    assert.equal(app.exited, false, 'still waiting for the slower binder release')
    await waitExit(app, 'both')
    assert.equal(released, true)
    assert.equal(existsSync(file), false)
    assert.equal(calls.cleanupPrint, 1)
    assert.deepEqual(calls.release, ['/tmp/a.binder'])
    assert.equal(app.prevented, 1, 'exactly one hold')
    assert.equal(app.quitCalls, 2)
  }

  check('a binder release that throws never blocks the print removal or the quit')
  {
    const print = makePrint()
    await print.prepare(makeEvent())
    const file = print.exported[0]
    const app = makeApp()
    wire(app, print, {
      binders: ['/tmp/a.binder'],
      releaseBinder: async () => {
        throw new Error('simulated release failure')
      }
    })
    app.quit()
    await waitExit(app, 'release failure')
    assert.equal(existsSync(file), false)
  }

  check('no pending work: the quit is untouched')
  {
    const print = makePrint()
    const app = makeApp()
    const calls = wire(app, print)
    app.quit()
    assert.equal(app.exited, true, 'exits at once')
    assert.equal(app.quitCalls, 1)
    assert.equal(app.prevented, 0)
    assert.equal(calls.cleanupPrint, 0)
    assert.deepEqual(calls.release, [])
  }

  check('a quit the person cancels removes nothing')
  {
    const print = makePrint()
    await print.prepare(makeEvent())
    const file = print.exported[0]
    const app = makeApp({ cancel: true })
    const calls = wire(app, print, { binders: ['/tmp/a.binder'] })
    app.quit()
    await sleep(30)
    assert.equal(app.willQuitEvents, 0)
    assert.equal(existsSync(file), true, 'the print file stays')
    assert.equal(calls.cleanupPrint, 0)
    assert.deepEqual(calls.release, [])
    assert.equal(print.mod.pendingPrintSpoolCount(), 1)
    // The person quits for real later: the same handler then commits.
    app.cancel = false
    app.quit()
    await waitExit(app, 'quit after a cancelled quit')
    assert.equal(existsSync(file), false)
    assert.equal(calls.cleanupPrint, 1)
  }

  check('cancelled dialog, removal locked, unlocked, then an immediate quit leaves nothing on disk')
  {
    let locked = true
    const print = makePrint({
      adapter: mockAdapter(async () => ({ status: 'cancelled' })),
      removeFolder: async (folder) => {
        if (locked) throw new Error('EBUSY: simulated locked file')
        rmSync(folder, { recursive: true, force: true })
      }
    })
    const ev = makeEvent(5)
    const prepared = await print.prepare(ev)
    const file = print.exported[0]
    const result = await print.execute(ev, { spoolId: prepared.spoolId, action: 'system_print' })
    assert.equal(result.outcome, 'cancelled')
    assert.equal(result.cleanedUp, false, 'a failed removal is never reported as cleaned up')
    assert.equal(existsSync(file), true)
    locked = false
    const app = makeApp()
    wire(app, print)
    app.quit()
    await waitExit(app, 'unlock then quit')
    assert.equal(existsSync(file), false, 'print-vector.pdf is gone when the process exits')
    assert.equal(print.mod.pendingPrintSpoolCount(), 0)
  }

  check('a copy still in use is not deleted by the quit')
  {
    let release
    const gate = new Promise((resolve) => {
      release = resolve
    })
    let adapterStarted = false
    const print = makePrint({
      adapter: mockAdapter(async () => {
        adapterStarted = true
        await gate
        return { status: 'submitted' }
      })
    })
    const ev = makeEvent(6)
    const prepared = await print.prepare(ev)
    const file = print.exported[0]
    const inFlight = print.execute(ev, { spoolId: prepared.spoolId, action: 'system_print' })
    for (let i = 0; i < 500 && !adapterStarted; i += 1) await sleep(2)
    assert.equal(adapterStarted, true)
    const app = makeApp()
    wire(app, print)
    app.quit()
    await waitExit(app, 'in use')
    assert.equal(existsSync(file), true, 'the spool a dialog still holds is left alone')
    release()
    const done = await inFlight
    assert.equal(done.outcome, 'printed')
    assert.equal(done.cleanedUp, true, 'the owning action removes it once it is finished')
    assert.equal(existsSync(file), false)
  }

  check('the wait is bounded and a second quit request never starts a second cleanup')
  {
    const print = makePrint()
    await print.prepare(makeEvent())
    const app = makeApp()
    const calls = wire(app, print, { timeoutMs: 80, cleanupPrint: () => new Promise(() => undefined) })
    const started = Date.now()
    app.quit()
    app.quit() // SIGTERM or a second window close while the wait is open
    assert.equal(app.exited, false)
    await waitExit(app, 'bounded wait')
    const elapsed = Date.now() - started
    assert.ok(elapsed >= 70 && elapsed < 2000, `released by the deadline, not hung (${elapsed} ms)`)
    assert.equal(calls.cleanupPrint, 1, 'one cleanup, one wait')
    rmSync(print.exported[0] ? path.dirname(print.exported[0]) : workDir, { recursive: true, force: true })
  }

  check('a save being written finishes first, even past the cleanup deadline')
  {
    let finishSave = () => {}
    const save = new Promise((resolve) => { finishSave = resolve })
    const app = makeApp()
    let released = false
    const calls = wire(app, makePrint(), { binders: ['/tmp/a.binder'], timeoutMs: 80, saves: [save],
      releaseBinder: async () => { await save; released = true } })
    assert.equal(calls.handler.reopenLater(), false, 'a window opens as usual before the quit')
    app.quit()
    await new Promise((resolve) => setTimeout(resolve, 250))
    assert.equal(app.exited, false, 'held while the save is written')
    assert.equal(calls.handler.reopenLater('/tmp/next.pdf'), true, 'no file opens in an app that is about to exit')
    assert.equal(calls.handler.reopenLater(), true, 'no window opens in an app that is about to exit')
    assert.deepEqual(calls.startAgain, [], 'it starts again only after the save')
    finishSave(true)
    await waitExit(app, 'save finished')
    assert.equal(released, true, 'the private copy and lock go after the save, before the exit')
    assert.deepEqual(calls.release, ['/tmp/a.binder'])
    assert.deepEqual(calls.startAgain, ['/tmp/next.pdf'], 'the app the person reopened starts again with that file')
    const alone = makeApp()
    const plain = wire(alone, makePrint(), { saves: [new Promise(() => {})], saveTimeoutMs: 80 })
    alone.quit()
    assert.equal(alone.exited, false, 'a save with no open binder holds the quit too')
    await waitExit(alone, 'a save that never ends does not trap the person')
    assert.deepEqual(plain.startAgain, [], 'an ordinary quit stays quit')
  }

  check('a replaced spool folder is never removed, never reported cleaned up, and never wipes unrelated files')
  {
    let removals = 0
    const print = makePrint({
      removeFolder: async (folder) => {
        removals += 1
        rmSync(folder, { recursive: true, force: true })
      }
    })
    const ev = makeEvent(8)
    const prepared = await print.prepare(ev)
    const file = print.exported[0]
    const folder = path.dirname(file)
    const moved = `${folder}.moved`
    renameSync(folder, moved)
    mkdirSync(folder, { mode: 0o700 })
    const keep = path.join(folder, 'keep.txt')
    writeFileSync(keep, 'unrelated')
    const cancelled = await print.execute(ev, { spoolId: prepared.spoolId, action: 'cancel' })
    assert.equal(cancelled.outcome, 'cancelled')
    assert.equal(cancelled.cleanedUp, false, 'a changed identity is not a successful cleanup')
    const app = makeApp()
    wire(app, print, { timeoutMs: 500 })
    app.quit()
    await waitExit(app, 'replaced folder')
    assert.equal(removals, 0, 'no removal was attempted on a path that is no longer ours')
    assert.equal(readFileSync(keep, 'utf8'), 'unrelated')
    assert.equal(existsSync(path.join(moved, 'print-vector.pdf')), true)
    assert.equal(print.mod.pendingPrintSpoolCount(), 1, 'still reported as pending')
    rmSync(folder, { recursive: true, force: true })
    rmSync(moved, { recursive: true, force: true })
  }

  check('CX52-4: native close and quit protect workspace edits in a saved binder')
  {
    const src = readFileSync(indexTsPath, 'utf8')
    const start = src.indexOf('  let closePromptOpen = false')
    const end = src.indexOf("  win.on('closed'", start)
    const dirtyStart = src.indexOf("  ipcMain.on('session:setDirty'")
    const dirtyEnd = src.indexOf("  ipcMain.handle('shell:reveal'", dirtyStart)
    const { code } = esbuild.transformSync(src.slice(dirtyStart, dirtyEnd) + src.slice(start, end), { loader: 'ts' })
    for (const quitting of [false, true]) {
      let dialogs = 0
      let choice = 0
      let prevented = false
      let finished = false
      const listeners = {}
      const win = {
        on: (event, fn) => { listeners[event] = fn },
        close() {
          prevented = false
          listeners.close({ preventDefault() { prevented = true } })
          finished = !prevented
        }
      }
      const app = {
        on: (event, fn) => { listeners[event] = fn },
        quit() { listeners['before-quit'](); win.close() }
      }
      const ipcMain = { on: (event, fn) => { listeners[event] = fn } }
      new Function('app', 'win', 'dialog', 'liveApprovals', 'ipcMain', `
        let liveWindowReady = true, liveWindowBlock, allowWindowClose = false
        let rendererDirty = false, rendererWorkspaceDirty = false
        const windowContentsId = 1, assertTrustedIpc = () => {}
        const isDev = false, packageUiSmoke = false, rejectLiveRequests = () => {}
        ${code}
      `)(app, win, { showMessageBox: async () => { dialogs++; return { response: choice } } }, { close() {} }, ipcMain)
      listeners['session:setDirty']({}, false, true)
      const attempt = () => quitting ? app.quit() : win.close()
      attempt()
      assert.equal(prevented, true)
      await Promise.resolve()
      assert.equal(dialogs, 1)
      assert.equal(finished, false)
      choice = 1
      attempt()
      await Promise.resolve()
      assert.equal(dialogs, 2)
      assert.equal(finished, true)
    }
  }

  check('static guard: index.ts uses the exported handler and print.ts holds no quit hook')
  {
    const strip = (text) => text.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '')
    const indexSrc = strip(readFileSync(indexTsPath, 'utf8'))
    const printSrc = strip(readFileSync(printTsPath, 'utf8'))
    assert.ok(/registerQuitCleanup\(app,/.test(indexSrc), 'index.ts registers the shared handler')
    assert.ok(/cleanupPrint:[^\n]*cleanupPendingPrintSpools\(\)/.test(indexSrc), 'the handler runs the print cleanup')
    assert.ok(/cleanupPrint:[^\n]*documentEdits\.keepOnly\(\[\]\)/.test(indexSrc), 'and removes the edited versions of the document')
    assert.ok(/hasPrintWork:/.test(indexSrc))
    assert.ok(/app\.on\('activate',\s*\(\)\s*=>\s*\{\s*if \(quitCleanup\.reopenLater\(\)\) return/.test(indexSrc), 'the Dock opens no window during a committed quit')
    assert.ok(/if \(!quitCleanup\.reopenLater\(target\)\) requestOpen/.test(indexSrc), 'a file opened from Finder waits too')
    assert.ok(/if \(!quitCleanup\.reopenLater\(file\) && file\) requestOpen/.test(indexSrc), 'so does a second launch')
    assert.ok(/savesInProgress:\s*\(\)\s*=>\s*\[\.\.\.exportsInProgress\]/.test(indexSrc), 'the quit waits for files being written')
    assert.equal(/app\.on\(\s*'will-quit',\s*\(event\)/.test(indexSrc), false, 'no second inline will-quit cleanup in index.ts')
    assert.equal(/quitCleanupDone/.test(indexSrc), false)
    assert.equal(/before-quit|will-quit|app\.on\(|app\.quit\(/.test(printSrc), false, 'print.ts has no quit hook')
  }

  const leaked = [...tempDirs()].filter((n) => !beforeTemp.has(n))
  assert.deepEqual(leaked, [], `Leaked print temp dirs: ${leaked.join(', ')}`)
  console.log(JSON.stringify({ ok: true, checks, leakedTempDirs: 0 }))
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
