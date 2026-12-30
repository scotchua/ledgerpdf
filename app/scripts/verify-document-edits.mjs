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
import { chmod, copyFile, mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises'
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
      contents: `export { DocumentEdits } from './document-edits'
export { registerDocumentOcrIpc } from './document-ocr'
export { registerNativeEditorIpc } from './native-editor'
export { OCR_PROGRAM_MISSING } from '../shared/document-edit'`,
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
  const make = (extra = {}) => new main.DocumentEdits({ ledger: () => ledger, fallbackDir: () => path.join(data, 'document-edits'), ...extra })
  const privateFiles = (dir = docs) => (existsSync(dir) ? readdirSync(dir) : []).filter((name) => name.includes('.wpt-')).sort()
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
    const edits = make()
    const a = await edits.create(original)
    assert.equal(path.dirname(a), docs, 'an edited version sits beside the document')
    assert.match(path.basename(a), /^\.Cash\.[0-9a-f-]{36}\.wpt-working\.pdf$/)
    assert.ok(JSON.parse(await readFile(ledger, 'utf8')).files[a], 'listed before the file exists')
    await copyFile(original, a)
    // The document closes while the file is still being written: deleting it now would let it come back.
    await edits.keepOnly([])
    assert.ok(existsSync(a))
    await edits.written(a)
    assert.equal(existsSync(a), false, 'deleted once the write ended')
    assert.equal(edits.pending(), false)

    const b = await edits.create(a)
    await copyFile(original, b)
    await edits.written(b)
    const c = await edits.create(b)
    await copyFile(original, c)
    await edits.written(c)
    assert.match(path.basename(c), /^\.Cash\.[0-9a-f-]{36}\.wpt-working\.pdf$/, 'names do not grow with each edit')
    const recovery = path.join(docs, '.Cash (edited).wpt-recovery.json')
    await edits.recoveryNames(recovery, [b])
    await writeFile(recovery, '{}')
    // The next autosave needs c. Until it is on disk, the old one still needs b.
    await edits.recoveryNames(recovery, [c], true)
    await edits.keepOnly([])
    assert.ok(existsSync(b) && existsSync(c))
    await edits.recoveryNames(recovery, [c])

    // A crash. The next start deletes b and keeps what the autosave names.
    const next = make()
    const stray = path.join(docs, 'Not ours.pdf')
    await copyFile(original, stray)
    const list = JSON.parse(await readFile(ledger, 'utf8'))
    list.files[stray] = {}
    // The list proves nothing by itself: not a name in the right shape, and not one whose file changed since.
    const shaped = path.join(docs, `.Cash.${randomUUID()}.wpt-working.pdf`)
    const plainName = path.join(docs, '.Cash.wpt-working.pdf')
    const swapped = await next.create(original)
    await copyFile(original, swapped)
    await next.written(swapped)
    const entry = JSON.parse(await readFile(ledger, 'utf8')).files[swapped]
    assert.equal(entry.sha256, originalSha)
    await writeFile(swapped, 'someone else wrote this')
    for (const file of [shaped, plainName]) await copyFile(original, file)
    Object.assign(list.files, { [shaped]: {}, [plainName]: { sha256: originalSha }, [swapped]: entry })
    await writeFile(ledger, JSON.stringify(list))
    const restarted = make()
    assert.deepEqual(await restarted.startUp(), [], 'nothing was on screen, so nothing is reported lost')
    for (const file of [shaped, plainName, swapped]) {
      assert.ok(existsSync(file), 'only bytes this app wrote are deleted')
      await rm(file)
    }
    assert.equal(existsSync(b), false)
    assert.ok(existsSync(c) && existsSync(stray), 'the list can only ever delete a private file')
    const source = (file, sha256 = originalSha) => ({ path: file, fingerprint: { sha256 } })
    assert.deepEqual(await restarted.available(recovery, [source(c), source(original), source(b), null, 7]), [c])
    assert.deepEqual(await restarted.available(recovery, [source(c, 'f'.repeat(64))]), [], 'changed bytes are not offered')
    assert.deepEqual(await restarted.available(`${recovery}x`, [source(c)]), [], 'another autosave cannot name it')
    await restarted.recoveryRemoved(recovery)
    assert.equal(existsSync(c), false)
    await rm(recovery)
    await rm(stray)

    // An autosave that is gone by the next start keeps nothing.
    const d = await next.create(original)
    await copyFile(original, d)
    await next.written(d)
    await next.recoveryNames(recovery, [d])
    await make().startUp()
    assert.equal(existsSync(d), false)
    assert.deepEqual(privateFiles(), [])

    // Edits on screen that no autosave holds are named at the next start. Those one holds are not.
    const shown = make()
    const g = await shown.create(original)
    await copyFile(original, g)
    await shown.written(g)
    const h = await shown.create(g)
    await copyFile(original, h)
    await shown.written(h)
    assert.deepEqual(shown.origins([h, original]), [original], 'an edit of an edit still comes from the original')
    await shown.noteUnsaved([h])
    const crashed = await readFile(ledger, 'utf8')
    await shown.recoveryNames(recovery, [h], true)
    assert.equal(JSON.parse(await readFile(ledger, 'utf8')).files[h].unsaved, true, 'not safe until the autosave is written')
    await shown.noteUnsaved([h])
    assert.equal(JSON.parse(await readFile(ledger, 'utf8')).files[h].unsaved, true, 'nor after a write that failed')
    await shown.recoveryNames(recovery, [h])
    await writeFile(recovery, '{}')
    assert.deepEqual(await make().startUp(), [])
    assert.ok(existsSync(h) && !existsSync(g))
    await rm(recovery)
    await writeFile(ledger, crashed)
    assert.deepEqual(await make().startUp(), ['Cash.pdf'])
    assert.deepEqual(await make().startUp(), [], 'reported once')
    assert.deepEqual(privateFiles(), [])

    // Nothing is deleted while something may still be reading it.
    let settle
    const waiting = make({ settled: () => new Promise((resolve) => { settle = resolve }) })
    const e = await waiting.create(original)
    await copyFile(original, e)
    await waiting.written(e)
    const closing = waiting.keepOnly([])
    await new Promise((resolve) => setTimeout(resolve, 30))
    assert.ok(existsSync(e))
    settle()
    await closing
    assert.equal(existsSync(e), false)

    // Saving over the original first copies the bytes that were opened.
    const over = make()
    const copy = await over.snapshot(original, originalSha)
    assert.equal(digest(copy), originalSha)
    assert.equal(await over.snapshot(original, 'f'.repeat(64)), undefined)
    await over.keepOnly([])
    assert.deepEqual(privateFiles(), [])

    if (process.platform !== 'win32' && process.getuid() !== 0) {
      const locked = path.join(root, 'locked')
      await mkdir(locked)
      await copyFile(original, path.join(locked, 'Cash.pdf'))
      await chmod(locked, 0o500)
      const f = await over.create(path.join(locked, 'Cash.pdf'))
      assert.equal(path.dirname(f), path.join(data, 'document-edits'), 'a read-only folder falls back to the app folder')
      await over.discard([f])
      await chmod(locked, 0o700)
    }
  }

  // ---- the edited document
  const edits = make()
  const opened = new Set([original])
  const document = {
    isCurrent: (file) => edits.owns(file),
    create: (near) => edits.create(near),
    accept: async (file) => { await edits.written(file); opened.add(file) },
    discard: (files) => edits.discard(files)
  }
  let engine = (command) => {
    const run = python(['-m', 'workpaper_engine.cli'], JSON.stringify(command))
    return JSON.parse(run.stdout)
  }
  const commands = []
  const shared = {
    assertTrusted: () => {},
    runEngine: async (command) => { commands.push(command); return engine(command) },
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

  const kept = privateFiles()
  engine = batch('WorkpaperError: SEARCHABLE_NO_BACKEND: No local OCR backend is available.')
  const missing = await call('document:recognizeText', [page(original), page(more.output)])
  assert.equal(missing.length, 1, 'every other file would fail the same way')
  assert.equal(missing[0].error, main.OCR_PROGRAM_MISSING)
  assert.match(missing[0].error, /^Tesseract, .* is not installed on this computer/)
  // The missing program is reported even after a file that failed for its own reason.
  engine = (command) => command.cmd !== 'searchable_copy_batch' ? real(command)
    : { ok: false, error: command.path === original ? 'SEARCHABLE_TOO_MANY_PAGES: x' : 'SEARCHABLE_NO_BACKEND: x' }
  const both = await call('document:recognizeText', [page(original), page(more.output)])
  assert.match(both[0].error, /up to 500 pages/)
  assert.equal(both[1].error, main.OCR_PROGRAM_MISSING)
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

  await edits.keepOnly([])
  assert.deepEqual(privateFiles(), [])
  console.log('verify-document-edits: PASS')
} finally {
  await rm(root, { recursive: true, force: true })
}
