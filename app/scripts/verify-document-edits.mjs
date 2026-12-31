/**
 * The files behind an edited document, headless, against the real engine.
 * Synthetic data only.
 *
 * Covers which private files stay and which are deleted (including after a
 * crash), putting an edit into the open document, and reading scanned pages.
 */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createHash, randomUUID } from 'node:crypto'
import { spawnSync } from 'node:child_process'
import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { chmod, copyFile, mkdir, mkdtemp, readFile, realpath, rm, symlink, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'
import { buildPython, REPO } from './lib/build-python.mjs'

const require = createRequire(import.meta.url)
const root = await realpath(await mkdtemp(path.join(tmpdir(), 'wpt-document-edits-')))
const digest = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')
const python = (args, input) => spawnSync(buildPython(), args,
  { cwd: path.join(REPO, 'engine'), input, encoding: 'utf-8', env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } })

try {
  await build({
    stdin: {
      contents: `export { DocumentEdits, assertNotOriginalHash, DESTINATION_ORIGINAL, DESTINATION_UNREADABLE } from './document-edits'
export { registerDocumentOcrIpc } from './document-ocr'
export { registerNativeEditorIpc } from './native-editor'
export { originalRecoveryPathFor } from './persistence'
export { registerQuitCleanup } from './quit-cleanup'
export { runJsonCommand } from '../shared/json-process'
export { plainError } from '../shared/plain-errors'
export { EDITS_FOLDER_UNUSABLE, OCR_PROGRAM_MISSING } from '../shared/document-edit'`,
      resolveDir: fileURLToPath(new URL('../src/main', import.meta.url)), loader: 'ts'
    },
    bundle: true, platform: 'node', format: 'cjs', outfile: path.join(root, 'main.cjs'), external: ['electron'], logLevel: 'silent'
  })
  const handlers = new Map()
  const Module = require('node:module')
  const load = Module._load
  Module._load = function (name, ...rest) {
    return name === 'electron' ? { ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) } } : load.call(this, name, ...rest)
  }
  const main = require(path.join(root, 'main.cjs'))
  Module._load = load

  const docs = path.join(root, 'docs')
  const data = path.join(root, 'data')
  await mkdir(docs)
  const ledger = path.join(data, 'document-edits.json')
  const folder = path.join(data, 'document-edits')
  const make = (extra = {}) => new main.DocumentEdits({ ledger: () => ledger, dir: () => folder, ...extra })
  const privateFiles = (dir = folder) => (existsSync(dir) ? readdirSync(dir) : []).filter((name) => name.includes('.wpt-')).sort()
  const original = path.join(docs, 'Cash.pdf')
  const made = python(['-c', `import pikepdf
from pikepdf import Dictionary, Name
from PIL import Image, ImageDraw, ImageFont
import io
pdf = pikepdf.Pdf.new()
font = pdf.make_indirect(Dictionary(Type=Name('/Font'), Subtype=Name('/Type1'), BaseFont=Name('/Helvetica')))
for text in (b'Original audit narrative line one.', b'Second page stays as it is.'):
    page = pdf.add_blank_page(page_size=(612, 792))
    page.Resources = Dictionary(Font=Dictionary(F1=font))
    page.Contents = pdf.make_stream(b'BT /F1 11 Tf 1 0 0 1 72 700 Tm (' + text + b') Tj ET')
pdf.save(${JSON.stringify(original)})`])
  assert.equal(made.status, 0, made.stderr)
  const originalSha = digest(original)

  // ---- which files stay
  {
    const save = async (edits, near = original) => {
      const file = await edits.create(near)
      await copyFile(original, file)
      await edits.written(file)
      return file
    }
    const listed = async () => JSON.parse(await readFile(ledger, 'utf8'))
    const edits = make()
    const a = await edits.create(original)
    assert.equal(path.dirname(a), folder, 'edited pages stay in the app’s own folder')
    assert.match(path.basename(a), /^\.Cash\.[0-9a-f-]{36}\.wpt-working\.pdf$/)
    assert.ok((await listed()).files[a], 'listed before the file exists')
    await copyFile(original, a)
    // The document closes while the file is still being written: deleting it now would let it come back.
    await edits.keepOnly([])
    assert.ok(existsSync(a))
    await edits.written(a)
    assert.equal(existsSync(a), false, 'deleted once the write ended')
    assert.equal(edits.pending(), false)

    const b = await save(edits)
    const c = await save(edits, b)
    assert.match(path.basename(c), /^\.Cash\.[0-9a-f-]{36}\.wpt-working\.pdf$/, 'names do not grow with each edit')
    assert.deepEqual(edits.openEdits(), [b, c].map((file) => ({ path: file, origin: original })), 'an edit of an edit still comes from the original')
    const recovery = path.join(docs, '.Cash (edited).wpt-recovery.json')
    await edits.recoveryNames(recovery, [b])
    await writeFile(recovery, '{}')
    // The next autosave needs c. Until it is on disk, the old one still needs b.
    await edits.recoveryNames(recovery, [c], true)
    await edits.keepOnly([])
    assert.ok(existsSync(b) && existsSync(c))
    await edits.recoveryNames(recovery, [c])

    // A crash, and a list that someone changed: every name in it is a real file outside the folder with the right bytes.
    const name = () => `.Cash.${randomUUID()}.wpt-working.pdf`
    const outside = [path.join(docs, 'Not ours.pdf'), path.join(docs, name()), path.join(docs, '.Cash.wpt-working.pdf'),
      path.join(data, name())]
    for (const file of outside) await copyFile(original, file)
    const list = await listed()
    for (const file of outside) list.files[file] = { sha256: originalSha, recovery }
    list.files[path.join(folder, '..', path.basename(outside[3]))] = { sha256: originalSha }
    await writeFile(ledger, JSON.stringify(list))
    const plain = path.join(folder, 'Notes.pdf')
    await copyFile(original, plain)
    const linked = path.join(folder, name())
    if (process.platform !== 'win32') await symlink(outside[0], linked)
    const restarted = make()
    assert.equal(await restarted.startUp(), undefined, 'no work was unsaved, so nothing is reported lost')
    for (const file of [...outside, plain]) assert.ok(existsSync(file), `only the app’s own files are deleted: ${file}`)
    assert.equal(existsSync(b), false)
    assert.ok(existsSync(c), 'the autosave still names it')
    const source = (file, sha256 = originalSha) => ({ path: file, fingerprint: { sha256 } })
    assert.deepEqual(await restarted.available(recovery, [source(c), source(original), source(b), null, 7]), [c])
    assert.deepEqual(await restarted.available(recovery, [...outside, linked, plain].map((file) => source(file))), [],
      'an autosave and a list that agree still cannot name a file the app did not make')
    assert.deepEqual(await restarted.available(recovery, [source(c, 'f'.repeat(64))]), [], 'changed bytes are not offered')
    assert.deepEqual(await restarted.available(`${recovery}x`, [source(c)]), [], 'another autosave cannot name it')
    await writeFile(c, 'someone else wrote this')
    assert.deepEqual(await restarted.available(recovery, [source(c, createHash('sha256').update('someone else wrote this').digest('hex'))]), [],
      'an autosave cannot vouch for bytes the app did not write')
    await copyFile(original, c)
    await restarted.recoveryRemoved(recovery)
    assert.equal(existsSync(c), false)
    await rm(recovery)
    for (const file of [...outside, plain, linked]) await rm(file, { force: true })

    // A file put in place of a private one is not the app's to delete, in the same run or a later one.
    const swapping = make()
    const swapped = await save(swapping)
    await writeFile(swapped, 'someone else wrote this')
    await swapping.keepOnly([])
    assert.ok(existsSync(swapped))
    assert.equal(swapping.pending(), false, 'and it does not hold up quitting')
    await make().startUp()
    await make().startUp()
    assert.ok(existsSync(swapped))
    await rm(swapped)

    // A crash after the engine wrote the file and before its bytes were recorded, or before it was listed at all.
    const cut = make()
    const half = await cut.create(original)
    await copyFile(original, half)
    const unlisted = path.join(folder, name())
    await copyFile(original, unlisted)
    await make().startUp()
    assert.ok(!existsSync(half) && !existsSync(unlisted))

    // An autosave that is gone by the next start keeps nothing.
    const next = make()
    const d = await save(next)
    await next.recoveryNames(recovery, [d])
    await make().startUp()
    assert.equal(existsSync(d), false)
    assert.deepEqual(privateFiles(), [])

    // Work that nothing on disk holds is named at the next start, once, whatever file is on screen.
    const shown = make()
    await shown.noteUnsaved('Cash.pdf')
    assert.equal(shown.pending(), true)
    const crashed = await readFile(ledger, 'utf8')
    assert.equal(await make().startUp(), 'Cash.pdf')
    assert.equal(await make().startUp(), undefined, 'reported once')
    await writeFile(ledger, crashed)
    await shown.noteUnsaved(undefined)
    assert.equal(await make().startUp(), undefined, 'kept by an autosave or a save')
    await shown.noteUnsaved('Cash.pdf')
    await shown.keepOnly([])
    assert.equal(shown.pending(), false)
    assert.equal(await make().startUp(), undefined, 'the document was closed on purpose')

    // An undo step that was given up lets go of its file. One the window has not shown yet is not judged.
    const steps = make()
    const [one, two] = [await save(steps), await save(steps)]
    await steps.stillUsed([one])
    assert.ok(existsSync(one) && existsSync(two), 'the second is on its way into the document')
    await steps.stillUsed([one, two])
    await steps.recoveryNames(recovery, [two])
    await steps.stillUsed([one])
    assert.deepEqual(steps.openEdits().map((edit) => edit.path), [one], 'no agent may read it any more')
    assert.ok(existsSync(two), 'the last autosave still needs it')
    await steps.recoveryNames(recovery, [one])
    await steps.stillUsed([one])
    await steps.discard([])
    assert.ok(existsSync(one) && !existsSync(two), 'deleted once the next autosave is written')
    await steps.recoveryRemoved(recovery)
    await steps.keepOnly([])
    assert.deepEqual(privateFiles(), [])

    // What a write leaves behind when the app or the engine is stopped in the middle of it.
    const halves = ['.ledgerpdf-edit-ab12_x9z', `..${'a'.repeat(64)}.wpt-recovery.json.4242.${randomUUID()}.tmp`]
    const others = ['.ledgerpdf-edit-notes.pdf', 'Notes.tmp']
    for (const file of [...halves, ...others]) await writeFile(path.join(folder, file), 'synthetic')
    await make().startUp()
    assert.deepEqual([...halves, ...others].filter((file) => existsSync(path.join(folder, file))), others)
    for (const file of others) await rm(path.join(folder, file))

    // Nothing is deleted while something may still be reading it.
    let settle
    const waiting = make({ settled: () => new Promise((resolve) => { settle = resolve }) })
    const e = await save(waiting)
    const closing = waiting.keepOnly([])
    await new Promise((resolve) => setTimeout(resolve, 60))
    assert.ok(existsSync(e))
    settle()
    await closing
    assert.equal(existsSync(e), false)

    // Saving over the original first copies the bytes that were opened.
    const over = make()
    const copy = await over.snapshot(original, originalSha)
    assert.equal(digest(copy), originalSha)
    assert.equal(await over.snapshot(original, 'f'.repeat(64)), undefined)
    // ED-23: an unadopted snapshot is deleted immediately via notUsed; one in use is never deleted.
    await over.notUsed([copy])
    assert.equal(existsSync(copy), false, 'unused save-over snapshot is deleted before document closes')
    const adopted = await over.snapshot(original, originalSha)
    await over.stillUsed([adopted])
    await over.notUsed([adopted])
    assert.ok(existsSync(adopted), 'snapshot read by document or undo/redo is never deleted')
    await over.keepOnly([])
    assert.deepEqual(privateFiles(), [])
    const appSrc = await readFile(fileURLToPath(new URL('../src/renderer/src/App.tsx', import.meta.url)), 'utf8')
    assert.match(appSrc, /finally\s*\{\s*if\s*\(!sessionsReadFile\(answer\.snapshot,[^}]*window\.wpt\.editsNotUsed\(\[answer\.snapshot\]\)/,
      'App.tsx cleans up an unadopted save-over snapshot on every exit path')

    // ED-22: known original hashes refuse matching destinations and existing unreadable destinations,
    // while allowing missing destinations and readable non-matching files.
    const missingDest = path.join(docs, 'DoesNotExist.pdf')
    await main.assertNotOriginalHash(missingDest, [originalSha])
    const differentDest = path.join(docs, 'Different.pdf')
    await writeFile(differentDest, '%PDF-1.4\n% different\n%%EOF\n')
    await main.assertNotOriginalHash(differentDest, [originalSha])
    const renamedOriginal = path.join(docs, 'RenamedC.pdf')
    await copyFile(original, renamedOriginal)
    await assert.rejects(main.assertNotOriginalHash(renamedOriginal, [originalSha]), /made from that file/)
    await assert.rejects(
      main.assertNotOriginalHash(renamedOriginal, [originalSha], async () => {
        throw Object.assign(new Error('EACCES'), { code: 'EACCES' })
      }),
      /could not check.*Choose a different name/
    )
    await main.assertNotOriginalHash(renamedOriginal, [], async () => {
      throw Object.assign(new Error('EACCES'), { code: 'EACCES' })
    })
    if (process.platform !== 'win32' && process.getuid?.() !== 0) {
      await chmod(renamedOriginal, 0o000)
      try {
        await assert.rejects(main.assertNotOriginalHash(renamedOriginal, [originalSha]),
          /could not check.*Choose a different name/)
        await main.assertNotOriginalHash(renamedOriginal, [])
      } finally {
        await chmod(renamedOriginal, 0o600)
      }
      const brokenLink = path.join(docs, 'BrokenLink.pdf')
      await symlink(path.join(docs, 'NoSuchTarget.pdf'), brokenLink)
      try {
        await assert.rejects(main.assertNotOriginalHash(brokenLink, [originalSha]),
          /could not check.*Choose a different name/)
      } finally {
        await rm(brokenLink, { force: true })
      }
    }
    await rm(differentDest, { force: true })
    await rm(renamedOriginal, { force: true })

    // ED-26: committed quit deletes a file still marked as writing once published,
    // cancels nothing when quit is cancelled, and stays within the quit deadline.
    {
      const makeFakeApp = (cancel = false) => {
        const listeners = new Map()
        const app = {
          cancel, exited: false,
          on: (name, fn) => { listeners.set(name, [...(listeners.get(name) ?? []), fn]) },
          quit() {
            if (app.cancel) return
            let prevented = false
            for (const fn of listeners.get('will-quit') ?? []) fn({ preventDefault: () => { prevented = true } })
            if (!prevented) app.exited = true
          }
        }
        return app
      }
      const waitExit = async (app, ms = 2000) => {
        const deadline = Date.now() + ms
        while (!app.exited && Date.now() < deadline) await new Promise((resolve) => setTimeout(resolve, 5))
        assert.equal(app.exited, true)
      }
      let stops = 0
      const qEdits = make({ stopWriters: async () => { stops += 1 } })
      const published = await qEdits.create(original)
      await copyFile(original, published)
      const savedForRecovery = await save(qEdits)
      await writeFile(recovery, '{}')
      await qEdits.recoveryNames(recovery, [savedForRecovery])
      const fakeApp = makeFakeApp(true)
      main.registerQuitCleanup(fakeApp, {
        openBinders: () => [],
        releaseBinder: async () => {},
        hasPrintWork: () => qEdits.pending(),
        cleanupPrint: () => Promise.all([qEdits.keepOnly([]), qEdits.quitCleanup()]),
        timeoutMs: 300
      })
      fakeApp.quit()
      await new Promise((resolve) => setTimeout(resolve, 30))
      assert.equal(stops, 0, 'cancelled quit does not stop writers')
      assert.ok(existsSync(published), 'cancelled quit leaves in-flight file alone')
      fakeApp.cancel = false
      fakeApp.quit()
      await waitExit(fakeApp)
      assert.equal(stops, 1, 'committed quit stops running writers')
      assert.equal(existsSync(published), false, 'published writing file is deleted before exit')
      assert.ok(existsSync(savedForRecovery), 'autosave recovery file is preserved')
      await assert.rejects(qEdits.create(original), /closing/)
      await qEdits.recoveryRemoved(recovery)
      await rm(recovery, { force: true })
      assert.deepEqual(privateFiles(), [])

      // A long or hung writer does not stall quit past quit-cleanup's time limit.
      const slowEdits = make({ stopWriters: () => new Promise(() => {}) })
      const slowFile = await slowEdits.create(original)
      const slowApp = makeFakeApp(false)
      main.registerQuitCleanup(slowApp, {
        openBinders: () => [],
        releaseBinder: async () => {},
        hasPrintWork: () => slowEdits.pending(),
        cleanupPrint: () => Promise.all([slowEdits.keepOnly([]), slowEdits.quitCleanup()]),
        timeoutMs: 80
      })
      const started = Date.now()
      slowApp.quit()
      await waitExit(slowApp)
      assert.ok(Date.now() - started < 1000, 'quit stays inside its time limit even with a hung writer')
      await slowEdits.discard([slowFile])
      assert.deepEqual(privateFiles(), [])
    }

    {
      // Every name the app makes is one it knows again after a crash, and one the drive keeps as given.
      const odd = ['Line\u2028break', 'Two\nlines', 'Half \ud83d', '\u{1F4C4}'.repeat(60), '\u5e33'.repeat(90), 'e\u0301'.repeat(70), '...', ' ']
      for (const stem of odd) {
        const running = make()
        const file = await running.create(path.join(docs, `${stem}.pdf`))
        await copyFile(original, file)
        await running.written(file)
        assert.ok(privateFiles().includes(path.basename(file)), `the drive keeps this name: ${JSON.stringify(stem)}`)
        const marker = path.join(docs, 'odd.wpt-recovery.json')
        await writeFile(marker, '{}')
        await running.recoveryNames(marker, [file])
        const after = make()
        await after.startUp()
        assert.deepEqual(await after.available(marker, [{ path: file, fingerprint: { sha256: originalSha } }]), [file], JSON.stringify(stem))
        await rm(marker)
        await make().startUp()
        assert.deepEqual(privateFiles(), [], `nothing is left of ${JSON.stringify(stem)}`)
      }
      // A file named by an earlier build is found too.
      await copyFile(original, path.join(folder, name().replace('Cash', 'Line\u2028break')))
      await make().startUp()
      assert.deepEqual(privateFiles(), [])
    }

    {
      // What an engine run wrote while working goes with it, or at the next start after a run or an app that was killed.
      const scratches = () => readdirSync(folder).filter((one) => one.startsWith('scratch-'))
      const working = make()
      const first = await working.scratch()
      await writeFile(path.join(first, 'page.png'), 'a page')
      const second = await working.scratch()
      await mkdir(path.join(second, 'tmp1'))
      await writeFile(path.join(second, 'tmp1', 'page.png'), 'a page')
      assert.equal(working.pending(), true, 'quitting waits for a run that is only a preview')
      await working.dropScratch(first)
      assert.deepEqual(scratches(), [path.basename(second)])
      const outside = path.join(root, `scratch-${randomUUID()}`)
      await mkdir(outside)
      await writeFile(path.join(outside, 'theirs.txt'), 'not ours')
      if (process.platform !== 'win32') await symlink(outside, path.join(folder, `scratch-${randomUUID()}`))
      await mkdir(path.join(folder, 'scratch-notes'))
      await make().startUp()
      assert.equal(existsSync(second), false, 'left by a killed run, deleted at the next start')
      assert.ok(existsSync(path.join(outside, 'theirs.txt')), 'a link is never followed')
      assert.ok(existsSync(path.join(folder, 'scratch-notes')))
      for (const one of scratches()) await rm(path.join(folder, one), { recursive: true })
      const last = await working.scratch()
      await working.quitCleanup()
      assert.deepEqual([existsSync(last), working.pending()], [false, false], 'quitting deletes what a stopped run left')
      await assert.rejects(working.scratch(), /closing/)
      // A name that could not be listed leaves nothing to clean up.
      const full = make()
      await mkdir(`${ledger}.next`)
      await assert.rejects(full.create(original))
      await assert.rejects(full.snapshot(original, originalSha))
      await rm(`${ledger}.next`, { recursive: true })
      assert.equal(full.pending(), false)
    }

    {
      // Quit can come between naming the private file and starting the engine. Nothing starts, and nothing is thrown.
      const gone = new AbortController()
      gone.abort()
      const mark = path.join(root, 'started')
      const never = await main.runJsonCommand({ executable: process.execPath, cwd: root, env: process.env, command: { cmd: 'x' },
        args: ['-e', `require('fs').writeFileSync(${JSON.stringify(mark)}, '')`], signal: gone.signal })
      assert.deepEqual([never.ok, never.cancelled], [false, true])
      await new Promise((resolve) => setTimeout(resolve, 300))
      assert.equal(existsSync(mark), false)
    }

    // A full drive is explained without a path or a code.
    for (const raw of ["ENOSPC: no space left on device, open '/Users/a/Library/x.json.next'", 'ENOSPC: no space left on device, write',
      'OSError: [Errno 28] No space left on device', 'EIO: i/o error, write', 'E2BIG: argument list too long, spawn']) assert.equal(main.plainError(new Error(raw), 'plain'), 'plain')
    assert.equal(main.plainError('EIN: the number on this form is missing.', 'x'), 'EIN: the number on this form is missing.')
    assert.equal(main.plainError(main.EDITS_FOLDER_UNUSABLE, 'x'), main.EDITS_FOLDER_UNUSABLE)

    if (process.platform !== 'win32') {
      // A link in place of the folder leads somewhere the app does not own.
      const elsewhere = path.join(root, 'elsewhere')
      await mkdir(elsewhere)
      const theirs = path.join(elsewhere, name())
      await copyFile(original, theirs)
      await symlink(elsewhere, path.join(data, 'linked'))
      const fooled = make({ dir: () => path.join(data, 'linked') })
      await fooled.startUp()
      await assert.rejects(fooled.create(original))
      assert.ok(existsSync(theirs))
    }
  }

  // ---- where the autosave of a PDF that was never saved goes
  {
    const other = path.join(docs, 'Cash.txt.pdf')
    await copyFile(original, other)
    const where = main.originalRecoveryPathFor(original, folder)
    assert.equal(path.dirname(where), folder)
    assert.notEqual(main.originalRecoveryPathFor(other, folder), where)
    const cased = path.join(docs, 'Cash.PDF')
    if (existsSync(cased)) assert.equal(main.originalRecoveryPathFor(cased, folder), where, 'one file, however its name is typed')
    else {
      await copyFile(original, cased)
      assert.notEqual(main.originalRecoveryPathFor(cased, folder), where, 'two files whose names differ only by case')
      await rm(cased)
    }
    await rm(other)
  }

  // ---- the edited document
  const edits = make()
  const opened = new Set([original])
  const document = {
    isCurrent: (file) => edits.owns(file),
    create: (near) => edits.create(near),
    accept: async (file) => { await edits.written(file); opened.add(file) },
    discard: (files) => edits.discard(files),
    origin: (file) => edits.originOf(file)
  }
  let engine = (command) => {
    const run = python(['-m', 'workpaper_engine.cli'], JSON.stringify(command))
    return JSON.parse(run.stdout)
  }
  const commands = []
  const allowed = []
  const shared = {
    assertTrusted: () => {},
    runEngine: async (command, options) => { commands.push(command); allowed.push(options?.timeoutMs); return engine(command) },
    authorizeOriginal: (file) => {
      if (!opened.has(file)) throw new Error('refused')
      return file
    },
    isActiveWorkingCopy: () => false,
    document
  }
  let dialogs = 0
  main.registerNativeEditorIpc({
    ...shared, defaultDir: async () => docs, readApprovedRoots: async () => [root],
    dialog: { showOpenDialog: async () => ({ canceled: true, filePaths: [] }), showSaveDialog: async () => { dialogs++; return { canceled: true } } }
  })
  main.registerDocumentOcrIpc(shared)
  const event = { sender: Object.assign(new EventEmitter(), { id: 1 }) }
  const call = (channel, ...args) => handlers.get(channel)(event, ...args)
  const claim = (file, sourceIndex = 0) => ({ path: file, sha256: digest(file), pageCount: 2, sourceIndex })
  const change = async (id, text) => {
    const page = await call('nativeEditor:inspect', id, 0)
    const ops = [{ kind: 'replace_paragraph', paragraphId: page.page.paragraphs[0].id, text, allowExpandIntoClearSpace: true }]
    const preview = await call('nativeEditor:preview', id, 0, page.sha256, ops)
    return [id, 0, page.sha256, ops, preview.previewId]
  }

  const first = await call('nativeEditor:openOriginal', claim(original), true)
  assert.equal(first.name, 'Cash.pdf')
  const saved = await call('nativeEditor:apply', ...await change(first.sourceId, 'First change.'), undefined, true)
  assert.equal(dialogs, 0, 'no question about where to save')
  assert.equal(digest(original), originalSha, 'the original is only read')
  assert.ok(edits.owns(saved.output) && digest(saved.output) === saved.outputSha256)
  assert.equal(saved.outputName, 'Cash.pdf')
  assert.equal(privateFiles().length, 1)

  // The editor goes on with the new version, and so does a window opened later.
  const second = await call('nativeEditor:continueCopy', first.sourceId, saved.continueId)
  assert.equal(second.name, 'Cash.pdf')
  // The list of private files cannot be written: the person gets a plain sentence, and nothing is left behind.
  const beforeFull = privateFiles()
  await mkdir(`${ledger}.next`)
  await assert.rejects(call('nativeEditor:apply', ...await change(second.sourceId, 'No room.'), undefined, true),
    (error) => error.message === main.EDITS_FOLDER_UNUSABLE)
  await rm(`${ledger}.next`, { recursive: true })
  assert.deepEqual(privateFiles(), beforeFull)
  const more = await call('nativeEditor:apply', ...await change(second.sourceId, 'Second change.'), undefined, true)
  const later = await call('nativeEditor:openOriginal', claim(more.output), true)
  assert.equal(later.name, 'Cash.pdf')
  assert.ok(existsSync(saved.output), 'undo still needs the first version')

  // Outside the document, a private file is still refused, and a separate copy never lands in the document.
  await assert.rejects(call('nativeEditor:openOriginal', claim(more.output)), /stored|private|self-contained|saved/i)
  const apart = await call('nativeEditor:openOriginal', claim(original))
  const args = await change(apart.sourceId, 'Separate.')
  await assert.rejects(call('nativeEditor:apply', ...args, undefined, true), /not the open document/)
  assert.equal(await call('nativeEditor:apply', ...args), null)
  assert.equal(dialogs, 1)

  // A failed change leaves nothing behind.
  const files = privateFiles()
  const real = engine
  const failing = await change(later.sourceId, 'Third change.')
  engine = (command) => command.cmd === 'native_edit_apply' ? { ok: false, error: 'boom' } : real(command)
  await assert.rejects(call('nativeEditor:apply', ...failing, undefined, true))
  assert.deepEqual(privateFiles(), files)

  // ---- reading scanned pages
  const page = (file, pages = [0, 1]) => ({ path: file, sha256: digest(file), pageCount: 2, pages })
  const batch = (reply) => (command) => {
    if (command.cmd !== 'searchable_copy_batch' || reply === undefined) return real(command)
    if (typeof reply === 'string') return { ok: false, error: reply }
    spawnSync(process.execPath, ['-e', 'require("fs").copyFileSync(process.argv[1], process.argv[2])', command.path, command.output_path])
    return { ok: true, result: { output_path: command.output_path, ...reply } }
  }
  engine = batch({ pages: [{}], skipped: [{ code: 'ALREADY_SEARCHABLE' }] })
  const [read] = await call('document:recognizeText', [page(more.output)])
  assert.deepEqual([read.from, read.recognized, read.alreadySearchable, read.unread], [more.output, 1, 1, 0])
  assert.ok(edits.owns(read.path) && opened.has(read.path))
  assert.deepEqual(commands.at(-1).page_indices, [0, 1])
  assert.equal(commands.at(-1).expected_sha256, digest(more.output))

  // The engine stops by itself, well before the app would stop it and lose every page.
  assert.ok(commands.at(-1).time_limit_seconds >= 240 && allowed.at(-1) > commands.at(-1).time_limit_seconds * 1000)
  engine = batch({ pages: [{}], skipped: [{ code: 'OUT_OF_TIME' }] })
  const [partly] = await call('document:recognizeText', [page(more.output)])
  assert.deepEqual([partly.recognized, partly.unread, partly.outOfTime], [1, 0, 1])
  // The window did not take that version, so it is deleted at once. One the document reads never is.
  await edits.stillUsed([more.output])
  await edits.notUsed([partly.path, more.output, original])
  assert.ok(!existsSync(partly.path) && !edits.owns(partly.path) && existsSync(more.output) && existsSync(original))

  // A page that was tried and not read waits for the others next time, in whichever version of the file.
  engine = batch({ pages: [{}], skipped: [{ page_index: 0, code: 'READ_FAILED' }] })
  const [tried] = await call('document:recognizeText', [page(more.output)])
  assert.deepEqual(commands.at(-1).last_page_indices, [])
  engine = batch({ pages: [{}], skipped: [{ page_index: 1, code: 'NO_TEXT' }, { page_index: 0, code: 'OUT_OF_TIME' }] })
  const [next] = await call('document:recognizeText', [page(tried.path)])
  assert.deepEqual(commands.at(-1).last_page_indices, [0])
  // Time can run out before anything is read. That still counts as a try.
  engine = (command) => command.cmd !== 'searchable_copy_batch' ? real(command) : { ok: true, result: {
    output_path: null, pages: [], skipped: [{ page_index: 0, code: 'READ_FAILED' }, { page_index: 1, code: 'OUT_OF_TIME' }] } }
  const [none] = await call('document:recognizeText', [page(next.path)])
  assert.deepEqual(commands.at(-1).last_page_indices, [0, 1])
  assert.deepEqual([none.path, none.recognized, none.unread, none.outOfTime], [undefined, 0, 1, 1])
  assert.match(none.error, /Run it again/)
  engine = batch({ pages: [{}, {}], skipped: [] })
  const [rest] = await call('document:recognizeText', [page(next.path, [1])])
  assert.deepEqual(commands.at(-1).last_page_indices, [1], 'only pages asked for')
  const [all] = await call('document:recognizeText', [page(next.path)])
  assert.deepEqual(commands.at(-1).last_page_indices, [1, 0], 'the one tried longest ago comes first')
  await edits.notUsed([tried, next, rest, all].map((one) => one.path))

  const kept = privateFiles()
  engine = batch('WorkpaperError: SEARCHABLE_NO_BACKEND: No local OCR backend is available.')
  const missing = await call('document:recognizeText', [page(original), page(more.output)])
  assert.equal(missing.length, 1, 'every other file would fail the same way')
  assert.equal(missing[0].error, main.OCR_PROGRAM_MISSING)
  assert.match(missing[0].error, /^Tesseract, .* is missing or damaged\. On Windows, reinstall LedgerPDF/)
  // The missing program is reported even after a file that failed for its own reason.
  engine = (command) => command.cmd !== 'searchable_copy_batch' ? real(command)
    : { ok: false, error: command.path === original ? 'SEARCHABLE_TOO_MANY_PAGES: x' : 'SEARCHABLE_NO_BACKEND: x' }
  const both = await call('document:recognizeText', [page(original), page(more.output)])
  assert.match(both[0].error, /up to 500 pages/)
  assert.equal(both[1].error, main.OCR_PROGRAM_MISSING)
  // A reader that ran and failed is not a missing one, and the next file still gets its turn.
  engine = (command) => command.cmd !== 'searchable_copy_batch' ? real(command)
    : command.path === original ? { ok: false, error: 'WorkpaperError: SEARCHABLE_READ_FAILED: x' } : batch({ pages: [{}, {}], skipped: [] })(command)
  const slow = await call('document:recognizeText', [page(original), page(more.output)])
  assert.match(slow[0].error, /failed or took too long/)
  assert.doesNotMatch(slow[0].error, /not installed/)
  assert.deepEqual([slow[1].error, slow[1].recognized], [undefined, 2])
  await edits.discard([slow[1].path])
  engine = batch('SEARCHABLE_ALREADY_SEARCHABLE: Every page already has searchable text.')
  const [done] = await call('document:recognizeText', [page(original)])
  assert.deepEqual([done.error, done.path, done.alreadySearchable], [undefined, undefined, 2])
  engine = batch('SEARCHABLE_NO_TEXT: x')
  assert.match((await call('document:recognizeText', [page(original)]))[0].error, /No readable words/)
  assert.match((await call('document:recognizeText', [{ ...page(original), path: path.join(docs, 'Other.pdf') }]))[0].error, /./)
  engine = real
  const [text] = await call('document:recognizeText', [page(original)])
  assert.deepEqual([text.error, text.path, text.alreadySearchable], [undefined, undefined, 2], 'the engine says a text page is already searchable')
  assert.deepEqual(privateFiles(), kept, 'a file that was not used is deleted')
  assert.equal(digest(original), originalSha)

  // ED-26: when a running OCR call is cancelled at quit, later files in the batch are not started.
  let cancelledCalls = 0
  engine = (command) => {
    if (command.cmd !== 'searchable_copy_batch') return real(command)
    cancelledCalls += 1
    return { ok: false, error: 'Operation cancelled by user; stopped cleanly.', cancelled: true }
  }
  const stoppedBatch = await call('document:recognizeText', [page(original), page(more.output)])
  assert.equal(cancelledCalls, 1, 'cancelled OCR batch stops without starting later files')
  assert.deepEqual(stoppedBatch, [])
  assert.deepEqual(privateFiles(), kept)

  await edits.keepOnly([])
  assert.deepEqual(privateFiles(), [])
  console.log('verify-document-edits: PASS')
} finally {
  await rm(root, { recursive: true, force: true })
}
