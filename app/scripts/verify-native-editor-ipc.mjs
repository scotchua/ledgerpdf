/**
 * Headless main-process IPC verification for the Advanced Native PDF Editor.
 * Drives the real main-process handler bundle against the real Python engine.
 */
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { spawnSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'
import { buildPython, REPO } from './lib/build-python.mjs'

const require = createRequire(import.meta.url)
const root = await mkdtemp(path.join(tmpdir(), 'wpt-native-editor-ipc-'))

function runPythonEngine(command) {
  const proc = spawnSync(buildPython(), ['-m', 'workpaper_engine.cli'], {
    cwd: path.join(REPO, 'engine'),
    input: JSON.stringify(command),
    encoding: 'utf-8'
  })
  if (proc.error) throw proc.error
  return JSON.parse(proc.stdout)
}

try {
  // Generate a synthetic PDF via Python pikepdf
  const srcPdf = path.join(root, 'source.pdf')
  const outPdf1 = path.join(root, 'edited_1.pdf')
  const outPdf2 = path.join(root, 'edited_2.pdf')
  const genRes = spawnSync(
    buildPython(),
    [
      '-c',
      `import pikepdf; from pikepdf import Dictionary, Name
pdf = pikepdf.Pdf.new()
pg = pdf.add_blank_page(page_size=(612, 792))
font = pdf.make_indirect(Dictionary(Type=Name('/Font'), Subtype=Name('/Type1'), BaseFont=Name('/Helvetica')))
pg.Resources = Dictionary(Font=Dictionary(F1=font))
pg.Contents = pdf.make_stream(b'BT /F1 11 Tf 1 0 0 1 72 700 Tm (Original audit narrative line one.) Tj 1 0 0 1 72 685 Tm (Original audit narrative line two.) Tj ET')
pdf.save(${JSON.stringify(srcPdf)})`
    ],
    { encoding: 'utf-8' }
  )
  assert.equal(genRes.status, 0, genRes.stderr)

  const bundleOut = path.join(root, 'native-editor-main.cjs')
  await build({
    entryPoints: [fileURLToPath(new URL('../src/main/native-editor.ts', import.meta.url))],
    bundle: true,
    platform: 'node',
    format: 'cjs',
    outfile: bundleOut,
    external: ['electron'],
    logLevel: 'silent'
  })

  const handlers = new Map()
  const Module = require('node:module')
  const origLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') {
      return { ipcMain: { handle: (ch, fn) => handlers.set(ch, fn) } }
    }
    return origLoad.call(this, name, parent, isMain)
  }
  const { registerNativeEditorIpc } = require(bundleOut)
  Module._load = origLoad

  registerNativeEditorIpc({
    assertTrusted: () => {},
    runEngine: async (cmd) => runPythonEngine(cmd),
    dialog: { showOpenDialog: async () => ({ canceled: true, filePaths: [] }), showSaveDialog: async () => ({ canceled: true }) },
    defaultDir: async () => root,
    hiddenDevTest: true
  })

  const event = { sender: Object.assign(new EventEmitter(), { id: 1 }) }
  process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF = srcPdf
  const picked = await handlers.get('nativeEditor:choosePdf')(event)
  assert.ok(picked && picked.sourceId)

  const insp = await handlers.get('nativeEditor:inspect')(event, picked.sourceId, 0)
  assert.equal(insp.pageCount, 1)
  assert.equal(insp.page.paragraphs.length, 1)
  const paraId = insp.page.paragraphs[0].id

  const ops = [
    { kind: 'replace_paragraph', paragraphId: paraId, text: 'Reflowed audit memo across clear lines.', allowExpandIntoClearSpace: true },
    { kind: 'insert_textbox', spec: { text: 'Note: Verified', bbox: [72, 220, 260, 270], fontFamily: 'Liberation Sans', fontSizePt: 11 } },
    { kind: 'insert_vector', spec: { shape: 'rectangle', bbox: [72, 320, 200, 380], strokeRgb: [0.1, 0.2, 0.7], lineWidth: 1.5 } }
  ]
  const prev = await handlers.get('nativeEditor:preview')(event, picked.sourceId, 0, insp.sha256, ops)
  assert.ok(prev.previewId)
  assert.ok(prev.afterPngDataUrl.startsWith('data:image/png;base64,'))

  // Tampered operation rejected by preview pin
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = outPdf1
  await assert.rejects(
    handlers.get('nativeEditor:apply')(event, picked.sourceId, 0, insp.sha256, [ops[0]], prev.previewId),
    /Preview is stale/
  )

  const saved = await handlers.get('nativeEditor:apply')(event, picked.sourceId, 0, insp.sha256, ops, prev.previewId)
  assert.equal(saved.output, outPdf1)

  // Continue editing saved copy
  const cont = await handlers.get('nativeEditor:continueCopy')(event, picked.sourceId, saved.continueId)
  assert.equal(cont.sha256, saved.outputSha256)
  const insp2 = await handlers.get('nativeEditor:inspect')(event, cont.sourceId, 0, cont.sha256)
  assert.equal(insp2.page.textBoxes.length, 1)

  // Apply one more edit on continued copy
  const prev2 = await handlers.get('nativeEditor:preview')(
    event,
    cont.sourceId,
    0,
    cont.sha256,
    [{ kind: 'update_textbox', objectId: insp2.page.textBoxes[0].id, patch: { text: 'Note: Re-edited' } }]
  )
  process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS = outPdf2
  const saved2 = await handlers.get('nativeEditor:apply')(
    event,
    cont.sourceId,
    0,
    cont.sha256,
    [{ kind: 'update_textbox', objectId: insp2.page.textBoxes[0].id, patch: { text: 'Note: Re-edited' } }],
    prev2.previewId
  )
  assert.equal(saved2.output, outPdf2)

  // Mutate outPdf1 on disk and verify continueCopy rejects stale copy
  const bytes1 = await readFile(outPdf1)
  await writeFile(outPdf1, Buffer.concat([bytes1, Buffer.from('\n% altered\n')]))
  await assert.rejects(
    handlers.get('nativeEditor:continueCopy')(event, picked.sourceId, saved.continueId),
    /changed after it was saved/
  )

  console.log('verify-native-editor-ipc: PASS')
} finally {
  delete process.env.WPT_TEST_NATIVE_EDIT_OPEN_PDF
  delete process.env.WPT_TEST_NATIVE_EDIT_SAVE_AS
  await rm(root, { recursive: true, force: true })
}
