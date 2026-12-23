/** Headless main-process IPC verification for Split PDF (NAV-05 / SP-1..SP-6). */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { EventEmitter } from 'node:events'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '../engine')
const PY = path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const root = mkdtempSync(path.join(APP, '.split-ipc-verify-'))
const outDir = path.join(root, 'out')
const outDirBinder = path.join(root, 'out-binder')
const handoffFile = path.join(root, 'split-handoffs.json')
mkdirSync(outDir)
mkdirSync(outDirBinder)

const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')

async function runRealEngine(command) {
  const res = spawnSync(PY, ['-m', 'workpaper_engine.cli'], {
    cwd: ENGINE,
    input: JSON.stringify(command),
    encoding: 'utf-8',
    maxBuffer: 16 * 1024 * 1024
  })
  assert.ok(res.stdout && res.stdout.trim().startsWith('{'), res.stderr || res.stdout || `exit ${res.status}`)
  return JSON.parse(res.stdout)
}

try {
  // Build synthetic 4-page PDF + real binder PDF with ticks/tape/note
  const pdfPath = path.join(root, 'sample.pdf')
  const binderPath = path.join(root, 'binder.pdf')
  const gen = spawnSync(PY, ['-c', `
import sys
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
import pikepdf
from pikepdf import Array, Name, OutlineItem
from workpaper_engine.binder import export_binder

src = Path(sys.argv[1])
binder = Path(sys.argv[2])
raw = src.with_suffix('.raw.pdf')
c = Canvas(str(raw), pagesize=(612, 792), invariant=1)
for i in range(4):
    c.setFont('Helvetica', 13)
    c.drawString(72, 700, f'Split IPC Page {i + 1}')
    c.showPage()
c.save()
with pikepdf.open(raw) as pdf:
    with pdf.open_outline() as ol:
        ol.root.append(OutlineItem('Part A', Array([pdf.pages[0].obj, Name('/Fit')])))
        ol.root.append(OutlineItem('Part B', Array([pdf.pages[2].obj, Name('/Fit')])))
    pdf.save(src)
raw.unlink()

session = {
    'formatVersion': 2,
    'title': 'IPC Binder',
    'sources': [{'id': 's1', 'name': src.name, 'pages': 4}],
    'pages': [{'id': f'pg_{i+1}', 'source': 's1', 'index': i, 'rotate': 0} for i in range(4)],
    'marks': [{'id': 'mk_1', 'page': 'pg_1', 'kind': 'tick', 'nx': 0.7, 'ny': 0.2, 'color': 'green', 'label': 'T'}],
    'tapes': [{'id': 'tp_1', 'page': 'pg_1', 'nx': 0.5, 'ny': 0.5, 'title': 'Sum', 'entries': [{'op': '+', 'value': 125.0}]}],
    'bookmarks': [],
}
export_binder({
    'sources': {'s1': str(src)},
    'pages': session['pages'],
    'annotations': [
        {'kind': 'tick', 'page': 'pg_1', 'nx': 0.7, 'ny': 0.2, 'color': 'green', 'label': 'T'},
        {'kind': 'tape', 'page': 'pg_1', 'nx': 0.5, 'ny': 0.5, 'lines': ['Sum', '  125.00 T'],
         'tape': {'id': 'tp_1', 'title': 'Sum', 'entries': [{'op': '+', 'value': 125.0}]}},
    ],
    'bookmarks': [],
    'output': str(binder),
    'session': session,
})
`, pdfPath, binderPath], { cwd: ENGINE, encoding: 'utf-8' })
  assert.equal(gen.status, 0, gen.stderr)

  const mainBundle = path.join(root, 'split-main.cjs')
  const handoffBundle = path.join(root, 'split-handoff.cjs')
  await Promise.all([
    build({
      entryPoints: [fileURLToPath(new URL('../src/main/split-pdf.ts', import.meta.url))],
      bundle: true, platform: 'node', format: 'cjs', outfile: mainBundle, external: ['electron'], logLevel: 'silent'
    }),
    build({
      entryPoints: [fileURLToPath(new URL('../src/shared/split-pdf-handoff.ts', import.meta.url))],
      bundle: true, platform: 'node', format: 'cjs', outfile: handoffBundle, external: ['electron'], logLevel: 'silent'
    })
  ])

  const handlers = new Map()
  const Module = require('node:module')
  const originalLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') {
      return { ipcMain: { handle: (ch, fn) => handlers.set(ch, fn) } }
    }
    return originalLoad.call(this, name, parent, isMain)
  }
  const { registerSplitPdfIpc } = require(mainBundle)
  Module._load = originalLoad

  process.env.WPT_SPLIT_PDF_HANDOFF_FILE = handoffFile
  registerSplitPdfIpc({
    assertTrusted: () => {},
    runEngine: runRealEngine,
    dialog: { showOpenDialog: async () => ({ canceled: true, filePaths: [] }) },
    readApprovedRoots: async () => [root],
    hiddenDevTest: true
  })

  const event = { sender: Object.assign(new EventEmitter(), { id: 1 }) }
  const call = (ch, ...args) => handlers.get(`splitPdf:${ch}`)(event, ...args)

  // 1. Refuse symlink output dir
  if (process.platform !== 'win32') {
    const symDir = path.join(root, 'sym-out')
    symlinkSync(outDir, symDir)
    process.env.WPT_TEST_SPLIT_OUTPUT_DIR = symDir
    await assert.rejects(() => call('chooseOutputDir'), /symlink/i)
  }

  // 2. Preview + single-use apply + replay refusal
  process.env.WPT_TEST_SPLIT_OPEN_PDF = pdfPath
  process.env.WPT_TEST_SPLIT_OUTPUT_DIR = outDir
  const sel = await call('choosePdf')
  assert.equal(sel.info.page_count, 4)
  const dirSel = await call('chooseOutputDir')
  const prev = await call('preview', { grantId: sel.grantId, dirGrantId: dirSel.dirGrantId, mode: 'bookmarks' })
  assert.equal(prev.parts.length, 2)
  const applied = await call('apply', { desktopPreviewId: prev.desktopPreviewId })
  assert.equal(applied.outputs.length, 2)
  await assert.rejects(() => call('apply', { desktopPreviewId: prev.desktopPreviewId }), /expired or was already used/i)

  // 3. Overwrite refusal
  const prev2 = await call('preview', { grantId: sel.grantId, dirGrantId: dirSel.dirGrantId, mode: 'bookmarks' }).catch((e) => e)
  assert.match(String(prev2), /already exists/i)

  // 4. Binder session confirmation gate + handoff tampered-digest refusal + human approval
  const { createSplitHandoffItem, mutateSplitHandoffs } = require(handoffBundle)
  const hDir = path.join(root, 'out-handoff')
  mkdirSync(hDir)
  const item = createSplitHandoffItem(
    { path: binderPath, output_dir: hDir, mode: 'every_n', pages_per_part: 2, prefix: 'hb', expected_sha256: sha(binderPath) },
    'Human must confirm binder strip'
  )
  mutateSplitHandoffs((items) => { items.push(item); return { items, result: undefined } })
  const listed = await call('handoffList')
  assert.equal(listed.ok, true)
  const view = listed.views.find((v) => v.item.id === item.id)
  assert.ok(view && view.freshDigest && view.freshPreview?.will_strip_binder_session === true)
  // SPL-2: handoff view carries resolved source PDF, output dir, file list, and warnings
  assert.equal(view.sourceName, 'binder.pdf')
  assert.equal(view.sourcePath, binderPath)
  assert.equal(view.outputDirName, 'out-handoff')
  assert.equal(view.outputDirPath, hDir)
  assert.equal(view.freshPreview.parts.length, 2)
  assert.ok(view.freshPreview.warnings.length >= 1)

  // Wrong digest rejected
  const badDigest = await call('handoffResolve', item.id, 'approved', '0'.repeat(64), true)
  assert.equal(badDigest.ok, false)
  assert.match(badDigest.error, /changed after preview/i)

  // Missing binder confirmation rejected
  const noConfirm = await call('handoffResolve', item.id, 'approved', view.freshDigest, false)
  assert.equal(noConfirm.ok, false)
  assert.match(noConfirm.error, /confirm stripping/i)

  // Approved with valid digest + confirmation succeeds
  const approved = await call('handoffResolve', item.id, 'approved', view.freshDigest, true, 'Approved by reviewer')
  assert.equal(approved.ok, true)
  assert.equal(approved.item.status, 'approved')
  assert.equal(approved.result.outputs.length, 2)

  // Re-approving same proposal rejected
  const again = await call('handoffResolve', item.id, 'approved', view.freshDigest, true)
  assert.equal(again.ok, false)

  console.log('PASS verify-split-pdf-ipc: all checks passed')
} finally {
  delete process.env.WPT_TEST_SPLIT_OPEN_PDF
  delete process.env.WPT_TEST_SPLIT_OUTPUT_DIR
  delete process.env.WPT_SPLIT_PDF_HANDOFF_FILE
  rmSync(root, { recursive: true, force: true })
}
