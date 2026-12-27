/**
 * Headless main-process IPC verification for "PDF tools start with the document
 * that is already open" (OD-1, OD-2, OD-4, OD-5, OD-6).
 *
 * Starts from an ordinary state: synthetic PDFs opened only through main's
 * person-opened grant bookkeeping (`allowedInputs` + `openedInputCanonical`),
 * with zero pre-granted tool permissions and zero approved agent roots.
 */
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { EventEmitter } from 'node:events'
import { link, mkdir, mkdtemp, readFile, rename, rm, symlink, unlink, writeFile } from 'node:fs/promises'
import { realpathSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const require = createRequire(import.meta.url)
const root = await mkdtemp(path.join(tmpdir(), 'wpt-open-doc-ipc-'))
const native = (file) => realpathSync.native(file)
const sha = (bytes) => createHash('sha256').update(bytes).digest('hex')

const handlers = new Map()
const mainFrame = {}
const sender = Object.assign(new EventEmitter(), { id: 1, mainFrame, isDestroyed: () => false })
const event = { sender, senderFrame: mainFrame }

let openDialogCalls = 0
let saveDialogCalls = 0
let nextOpenDialog = null
let nextSaveDialog = null
let engineHook = null
const engineCalls = []
let diApprovedRoots = []

function makeDeferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

try {
  const entry = (rel) => fileURLToPath(new URL(`../src/main/${rel}`, import.meta.url))
  const bundles = {
    openDoc: path.join(root, 'open-document-original.cjs'),
    extract: path.join(root, 'extract-pages.cjs'),
    nativeEditor: path.join(root, 'native-editor.cjs'),
    splitPdf: path.join(root, 'split-pdf.cjs'),
    production: path.join(root, 'production.cjs'),
    accessibility: path.join(root, 'pdf-accessibility.cjs'),
    properties: path.join(root, 'document-properties.cjs'),
    formCopy: path.join(root, 'form-copy.cjs'),
    pdfTools: path.join(root, 'pdf-tools.cjs'),
    docIntel: path.join(root, 'document-intelligence.cjs'),
    compare: path.join(root, 'compare-pages.cjs'),
    formAuthor: path.join(root, 'form-author.cjs')
  }

  await Promise.all([
    ['open-document-original.ts', bundles.openDoc],
    ['extract-pages.ts', bundles.extract],
    ['native-editor.ts', bundles.nativeEditor],
    ['split-pdf.ts', bundles.splitPdf],
    ['production.ts', bundles.production],
    ['pdf-accessibility.ts', bundles.accessibility],
    ['document-properties.ts', bundles.properties],
    ['form-copy.ts', bundles.formCopy],
    ['pdf-tools.ts', bundles.pdfTools],
    ['document-intelligence.ts', bundles.docIntel],
    ['compare-pages.ts', bundles.compare],
    ['form-author.ts', bundles.formAuthor]
  ].map(([src, outfile]) =>
    build({
      entryPoints: [entry(src)],
      bundle: true,
      platform: 'node',
      format: 'cjs',
      outfile,
      external: ['electron'],
      logLevel: 'silent'
    })
  ))

  const Module = require('node:module')
  const originalLoad = Module._load
  Module._load = function (name, parent, isMain) {
    if (name === 'electron') {
      return {
        ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) },
        BrowserWindow: { fromWebContents: () => null },
        shell: { showItemInFolder: () => {} },
        app: { getPath: () => root }
      }
    }
    return originalLoad.call(this, name, parent, isMain)
  }

  const { createPersonOpenedAuthorizer } = require(bundles.openDoc)
  const { registerExtractPagesIpc } = require(bundles.extract)
  const { registerNativeEditorIpc } = require(bundles.nativeEditor)
  const { registerSplitPdfIpc } = require(bundles.splitPdf)
  const { registerProductionIpc } = require(bundles.production)
  const { registerPdfAccessibilityIpc } = require(bundles.accessibility)
  const { registerDocumentPropertiesIpc } = require(bundles.properties)
  const { registerFormCopyIpc } = require(bundles.formCopy)
  const { registerPdfToolsIpc } = require(bundles.pdfTools)
  const { registerDocumentIntelligenceIpc } = require(bundles.docIntel)
  const { registerComparePagesIpc } = require(bundles.compare)
  const { registerFormAuthorIpc } = require(bundles.formAuthor)
  Module._load = originalLoad

  // Synthetic fixtures: two same-named PDFs in distinct folders, plus negative fixtures.
  const folderA = path.join(root, 'clientA')
  const folderB = path.join(root, 'clientB')
  const folderUnopened = path.join(root, 'unopened')
  const folderAgent = path.join(root, 'agent')
  const folderOut = path.join(root, 'out')
  await Promise.all([folderA, folderB, folderUnopened, folderAgent, folderOut].map((d) => mkdir(d, { recursive: true })))

  const pdfBytes = (tag, pages = 3) =>
    Buffer.from(`%PDF-1.7\n% synthetic-${tag}-pages-${pages}\n${Array.from({ length: pages }, (_, i) => `page ${i + 1}`).join('\n')}\n`)

  const fileA = path.join(folderA, 'Statement.pdf')
  const fileB = path.join(folderB, 'Statement.pdf')
  const fileLong = path.join(folderB, 'LongReport.pdf')
  const fileSibling = path.join(folderB, 'Sibling.pdf')
  const fileOther = path.join(folderA, 'Other.pdf')
  const fileUnopened = path.join(folderUnopened, 'Secret.pdf')
  const fileAgent = path.join(folderAgent, 'Pushed.pdf')
  const fileWorking = path.join(folderA, '.Binder.wpt-working.pdf')
  const fileActiveWorking = path.join(folderA, 'active-working.pdf')
  const fileImage = path.join(folderA, 'Receipt.png')
  const stageDir = path.join(folderA, '.ledgerpdf-edit-copy-test')
  await mkdir(stageDir, { recursive: true })
  const fileStaged = path.join(stageDir, 'draft.pdf')

  const bytesA = pdfBytes('A', 3)
  const bytesB = pdfBytes('B', 3)
  const bytesLong = pdfBytes('LONG', 15)
  const bytesSibling = pdfBytes('SIBLING', 3)
  const bytesOther = pdfBytes('OTHER', 3)
  const bytesUnopened = pdfBytes('SECRET', 3)
  const bytesAgent = pdfBytes('AGENT', 3)
  const bytesWorking = pdfBytes('WORKING', 3)
  const bytesActiveWorking = pdfBytes('ACTIVE_WORKING', 3)
  const bytesImage = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00])
  const bytesStaged = pdfBytes('STAGED', 3)

  await Promise.all([
    writeFile(fileA, bytesA),
    writeFile(fileB, bytesB),
    writeFile(fileLong, bytesLong),
    writeFile(fileSibling, bytesSibling),
    writeFile(fileOther, bytesOther),
    writeFile(fileUnopened, bytesUnopened),
    writeFile(fileAgent, bytesAgent),
    writeFile(fileWorking, bytesWorking),
    writeFile(fileActiveWorking, bytesActiveWorking),
    writeFile(fileImage, bytesImage),
    writeFile(fileStaged, bytesStaged)
  ])

  const shaA = sha(bytesA)
  const shaB = sha(bytesB)
  const shaLong = sha(bytesLong)
  const shaUnopened = sha(bytesUnopened)
  const shaAgent = sha(bytesAgent)
  const shaWorking = sha(bytesWorking)
  const shaActiveWorking = sha(bytesActiveWorking)
  const shaImage = sha(bytesImage)
  const shaStaged = sha(bytesStaged)

  // Ordinary state (OD-6): only person-opened inputs are recorded; zero approved agent roots.
  const allowedInputs = new Set()
  const openedInputCanonical = new Map()
  const activeWorkingCopies = new Set([native(fileActiveWorking)])

  const personOpen = (file) => {
    const abs = path.resolve(file)
    allowedInputs.add(abs)
    openedInputCanonical.set(abs, realpathSync(abs))
  }

  personOpen(fileA)
  personOpen(fileB)
  personOpen(fileLong)
  personOpen(fileWorking)
  personOpen(fileActiveWorking)
  personOpen(fileImage)
  personOpen(fileStaged)
  // Agent-pushed source: in allowedInputs ONLY (never in openedInputCanonical), matching applyLivePush.
  allowedInputs.add(native(fileAgent))

  const authorizeOriginal = createPersonOpenedAuthorizer({ allowedInputs, openedInputCanonical })
  const isActiveWorkingCopy = (canonical) => activeWorkingCopies.has(canonical)

  const dialog = {
    showOpenDialog: async () => {
      openDialogCalls += 1
      if (typeof nextOpenDialog === 'function') {
        const fn = nextOpenDialog
        nextOpenDialog = null
        return fn()
      }
      if (!nextOpenDialog) throw new Error('unexpected showOpenDialog')
      const res = nextOpenDialog
      nextOpenDialog = null
      return res
    },
    showSaveDialog: async () => {
      saveDialogCalls += 1
      if (typeof nextSaveDialog === 'function') {
        const fn = nextSaveDialog
        nextSaveDialog = null
        return fn()
      }
      if (!nextSaveDialog) throw new Error('unexpected showSaveDialog')
      const res = nextSaveDialog
      nextSaveDialog = null
      return res
    }
  }

  const pageCountFor = (bytes) => {
    const m = /pages-(\d+)/.exec(bytes.toString('utf8'))
    return m ? Number(m[1]) : 3
  }

  const runEngine = async (command) => {
    engineCalls.push(command)
    if (engineHook) await engineHook(command)
    const cmd = command.cmd
    if (cmd === 'extract_info') {
      const bytes = await readFile(command.path)
      const count = pageCountFor(bytes)
      return {
        ok: true,
        result: {
          source_sha256: sha(bytes),
          page_count: count,
          labels: Array.from({ length: count }, (_, i) => String(i + 1)),
          bookmark_sections_status: 'none'
        }
      }
    }
    if (cmd === 'searchable_copy_info') {
      const bytes = await readFile(command.path)
      const count = pageCountFor(bytes)
      return {
        ok: true,
        result: {
          source_sha256: sha(bytes),
          page_count: count,
          labels: Array.from({ length: count }, (_, i) => String(i + 1))
        }
      }
    }
    if (cmd === 'redaction_copy_info') {
      const bytes = await readFile(command.path)
      const count = pageCountFor(bytes)
      return {
        ok: true,
        result: {
          source_sha256: sha(bytes),
          page_count: count,
          labels: Array.from({ length: count }, (_, i) => String(i + 1)),
          raster_dpi: 144
        }
      }
    }
    if (cmd === 'split_pdf_info') {
      const bytes = await readFile(command.path)
      const count = pageCountFor(bytes)
      return {
        ok: true,
        result: {
          source_sha256: sha(bytes),
          page_count: count,
          labels: Array.from({ length: count }, (_, i) => String(i + 1)),
          top_level_bookmarks: [],
          has_binder_session: false,
          warnings: []
        }
      }
    }
    if (cmd === 'inspect_pdf_accessibility') {
      const bytes = await readFile(command.path)
      const count = pageCountFor(bytes)
      const start = command.start_page_index ?? 0
      const limit = command.limit ?? 10
      const end = Math.min(count, start + limit)
      return {
        ok: true,
        result: {
          source_sha256: sha(bytes),
          page_count: count,
          start_page_index: start,
          limit,
          next_page_index: end < count ? end : null,
          title_state: 'present',
          language_state: 'present',
          marked_state: 'marked',
          structure_tree_state: 'present',
          pages: Array.from({ length: end - start }, (_, i) => ({
            page_index: start + i,
            text_state: 'present'
          }))
        }
      }
    }
    if (cmd === 'document_properties_info') {
      const bytes = await readFile(command.path)
      const count = pageCountFor(bytes)
      return {
        ok: true,
        result: {
          source_sha256: sha(bytes),
          page_count: count,
          title: 'Synthetic Statement',
          language: 'en-US',
          display_doc_title: true
        }
      }
    }
    if (cmd === 'compare_pdf_info') {
      const bytes = await readFile(command.path)
      return {
        ok: true,
        result: {
          sha256: sha(bytes),
          pageCount: pageCountFor(bytes)
        }
      }
    }
    if (cmd === 'probe') return { ok: true, probe: { pages: [{}, {}, {}] } }
    if (['stamp_copy', 'table_export', 'sanitize_copy', 'compress_copy', 'searchable_copy_batch', 'page_export'].includes(cmd)) {
      const bytes = await readFile(command.path)
      return {
        ok: true,
        result: {
          source_sha256: sha(bytes),
          rows: 4,
          columns: 3
        }
      }
    }
    if (cmd === 'docintel_invoke') {
      return {
        ok: true,
        result: {
          ok: true,
          result: {
            tool: command.tool,
            args: command.args,
            approved_roots: command.approved_roots,
            approved_files: command.approved_files,
            approved_outputs: command.approved_outputs
          }
        }
      }
    }
    if (cmd === 'production_space_analyze') {
      return {
        ok: true,
        result: {
          operation: cmd,
          path: command.path,
          authorized_inputs: command.authorized_inputs
        }
      }
    }
    throw new Error(`unexpected engine command: ${String(cmd)}`)
  }

  const common = {
    assertTrusted: () => {},
    runEngine,
    dialog,
    hiddenDevTest: false,
    authorizeOriginal,
    isActiveWorkingCopy,
    readApprovedRoots: async () => []
  }

  registerExtractPagesIpc(common)
  registerNativeEditorIpc({ ...common, defaultDir: async () => root })
  registerSplitPdfIpc(common)
  registerProductionIpc({ ...common, defaultDir: async () => root })
  registerPdfAccessibilityIpc(common)
  registerDocumentPropertiesIpc(common)
  registerFormCopyIpc(common)
  registerPdfToolsIpc(common)
  registerDocumentIntelligenceIpc({ ...common, readApprovedRoots: async () => diApprovedRoots, openedFiles: () => allowedInputs, defaultDir: async () => root, stateDir: () => path.join(root, 'docintel-state') })
  registerComparePagesIpc(common)
  registerFormAuthorIpc(common)

  const invoke = (channel, ...args) => {
    const fn = handlers.get(channel)
    assert.ok(fn, `missing IPC handler ${channel}`)
    return fn(event, ...args)
  }
  const claim = (file, sourceIndex, digest, pageCount = 3) => ({
    path: file,
    sha256: digest,
    pageCount,
    sourceIndex
  })

  // =========================================================================
  // OD-1: Every tool opens on the current document (clientB/Statement.pdf,
  // page index 2) with ZERO showOpenDialog calls.
  // =========================================================================
  for (const mode of ['extract', 'crop', 'searchable', 'redact']) {
    const sel = await invoke('extractPages:openOriginal', claim(fileB, 2, shaB), mode)
    assert.equal(sel.name, 'Statement.pdf')
    assert.equal(sel.source_sha256, shaB, `extractPages (${mode}) picked wrong same-named PDF`)
    assert.equal(sel.pageIndex, 2, `extractPages (${mode}) wrong physical page`)
    await invoke('extractPages:close', sel.sourceId)
  }

  const neSel = await invoke('nativeEditor:openOriginal', claim(fileB, 2, shaB))
  assert.equal(neSel.name, 'Statement.pdf')
  assert.equal(neSel.sha256, shaB)
  assert.equal(neSel.pageIndex, 2)
  await invoke('nativeEditor:close', neSel.sourceId)

  const splitSel = await invoke('splitPdf:openOriginal', claim(fileB, 2, shaB))
  assert.equal(splitSel.name, 'Statement.pdf')
  assert.equal(splitSel.info.source_sha256, shaB)
  await invoke('splitPdf:close', splitSel.grantId)

  const prodSel = await invoke('production:openOriginal', claim(fileB, 2, shaB))
  assert.equal(prodSel.path, native(fileB))
  assert.equal(prodSel.sha256, shaB)
  // Read-only single-file grant works on fileB...
  const prodInspect = await invoke('production:inspect', 'production_space_analyze', { path: prodSel.path })
  assert.equal(prodInspect.ok, true)
  // ...and NEVER grants a sibling PDF in the same folder!
  const prodSibling = await invoke('production:inspect', 'production_space_analyze', { path: fileSibling })
  assert.equal(prodSibling.ok, false)
  assert.match(prodSibling.error, /not selected/i)

  // Accessibility opens on the 10-page window containing physical page index 12 (start_page_index = 10).
  const a11ySel = await invoke('accessibility:openOriginal', claim(fileLong, 12, shaLong, 15))
  assert.equal(a11ySel.name, 'LongReport.pdf')
  assert.equal(a11ySel.report.source_sha256, shaLong)
  assert.equal(a11ySel.report.start_page_index, 10)
  await invoke('accessibility:close', a11ySel.sourceId)

  const propSel = await invoke('properties:openOriginal', claim(fileB, 2, shaB))
  assert.equal(propSel.name, 'Statement.pdf')
  assert.equal(propSel.info.source_sha256, shaB)
  await invoke('properties:close', propSel.sourceId)

  const formSel = await invoke('formCopy:openOriginal', claim(fileB, 2, shaB))
  assert.equal(formSel.name, 'Statement.pdf')
  assert.equal(formSel.sha256, shaB)
  assert.equal(formSel.pageIndex, 2)
  await invoke('formCopy:close', formSel.sourceId)

  // StampCopy & TableExport via pdfTools:run skip showOpenDialog when given options.original.
  nextSaveDialog = { canceled: false, filePath: path.join(folderOut, 'stamped.pdf') }
  const stampRes = await invoke('pdfTools:run', 'stamp', {
    footer: { center: 'Page {page}' },
    original: claim(fileB, 2, shaB)
  })
  assert.equal(stampRes.kind, 'stamp')
  assert.equal(stampRes.result.source_sha256, shaB)

  // The whole-document tools use the open document too, without a file picker.
  for (const [kind, cmd] of [['sanitize', 'sanitize_copy'], ['compress', 'compress_copy'],
    ['ocr', 'searchable_copy_batch'], ['pages', 'page_export']]) {
    const pickers = openDialogCalls
    const savers = saveDialogCalls
    if (kind === 'pages') nextOpenDialog = { canceled: false, filePaths: [folderOut] }
    else nextSaveDialog = { canceled: false, filePath: path.join(folderOut, `whole-${kind}.pdf`) }
    const res = await invoke('pdfTools:run', kind, { original: claim(fileB, 2, shaB) })
    assert.equal(res.kind, kind)
    assert.equal(res.result.source_sha256, shaB, `${kind}: used another file`)
    assert.equal(engineCalls.at(-1).cmd, cmd)
    // Only the images tool opens a picker, and that one asks for the folder.
    assert.equal(openDialogCalls - pickers, kind === 'pages' ? 1 : 0, `${kind}: asked for a PDF again`)
    assert.equal(saveDialogCalls - savers, kind === 'pages' ? 0 : 1, `${kind}: did not ask where to save once`)
    // Counted here, so the totals checked below cover only the other tools.
    openDialogCalls = pickers
    saveDialogCalls = savers
  }

  nextSaveDialog = { canceled: false, filePath: path.join(folderOut, 'table.xlsx') }
  const tableRes = await invoke('pdfTools:run', 'table', {
    page: 3,
    original: claim(fileB, 2, shaB)
  })
  assert.equal(tableRes.kind, 'table')
  assert.equal(tableRes.result.source_sha256, shaB)

  const compareSel = await invoke('comparePages:openOriginal', 'before', claim(fileB, 2, shaB))
  assert.equal(compareSel.name, 'Statement.pdf')
  assert.equal(compareSel.sha256, shaB)
  assert.equal(compareSel.pageIndex, 2)

  const authorSel = await invoke('formAuthor:openOriginal', claim(fileB, 2, shaB))
  assert.equal(authorSel.name, 'Statement.pdf')
  assert.equal(authorSel.source_sha256, shaB)
  assert.equal(authorSel.pageIndex, 2)
  await invoke('formAuthor:close', authorSel.sourceId)

  assert.equal(openDialogCalls, 0, 'OD-1 violated: showOpenDialog was called while opening current PDF')
  assert.equal(saveDialogCalls, 2, 'only StampCopy and TableExport should have opened save dialogs')

  // =========================================================================
  // OD-4: Document Intelligence works on the open file with zero earlier pick
  // and zero agent roots; sibling table_config write is never granted without
  // a save dialog; save dialog grants only that one destination file.
  // =========================================================================
  const diSel = await invoke('documentIntelligence:openOriginal', claim(fileB, 2, shaB))
  assert.equal(diSel.path, native(fileB))
  assert.equal(diSel.name, 'Statement.pdf')
  assert.equal(diSel.pageIndex, 2)
  assert.equal(openDialogCalls, 0)

  const diFirst = await invoke('documentIntelligence:invoke', {
    tool: 'document_analyze',
    args: { path: diSel.path }
  })
  assert.equal(diFirst.ok, true)
  assert.deepEqual(diFirst.result.approved_roots, [], 'must not widen approved_roots')
  assert.deepEqual(diFirst.result.approved_files, [native(fileB)], 'read-only single-file grant only')
  assert.deepEqual(diFirst.result.approved_outputs, [], 'openOriginal must never grant an output path')

  // Refusing to overwrite the granted input document in place via chooseSave.
  nextSaveDialog = { canceled: false, filePath: fileB }
  await assert.rejects(
    () => invoke('documentIntelligence:chooseSave', { suggestedName: 'Statement.pdf', format: 'pdf', sourcePath: fileB }),
    /cannot be overwritten in place/i
  )

  // A file open in the binder is refused under any name that reaches it, such as other capitals or a linked folder.
  const openBook = path.join(folderOut, 'open.xlsx')
  const sameBook = path.join(folderOut, 'same file.xlsx')
  await writeFile(openBook, 'synthetic workbook')
  await link(openBook, sameBook)
  personOpen(openBook)
  for (const target of [openBook, sameBook]) {
    nextSaveDialog = { canceled: false, filePath: target }
    await assert.rejects(
      () => invoke('documentIntelligence:chooseSave', { suggestedName: 'x.xlsx', format: 'xlsx', sourcePath: fileB }),
      /open in LedgerPDF/)
  }
  allowedInputs.delete(path.resolve(openBook))

  // Save dialog grants ONLY the chosen table_config.json path, still with zero approved_roots.
  const tableCfgOut = path.join(folderOut, 'Statement.table_config.json')
  nextSaveDialog = { canceled: false, filePath: tableCfgOut }
  const pickedSave = await invoke('documentIntelligence:chooseSave', {
    suggestedName: 'Statement.table_config.json',
    format: 'json',
    sourcePath: fileB
  })
  assert.equal(pickedSave.path, native(folderOut) + path.sep + 'Statement.table_config.json')

  const diSaveCfg = await invoke('documentIntelligence:invoke', {
    tool: 'document_tables_save_config',
    args: {
      path: diSel.path,
      output_path: pickedSave.path,
      config: { tableId: 't1', matrix: [['A', '1']] },
      preview_only: true
    }
  })
  assert.equal(diSaveCfg.ok, true)
  assert.deepEqual(diSaveCfg.result.approved_roots, [], 'save dialog must never widen folder permissions')
  assert.deepEqual(diSaveCfg.result.approved_outputs, [pickedSave.path])

  // =========================================================================
  // OD-2: Refusal tests — unopened path, agent-pushed source, working copy,
  // private stage file, non-PDF/image, changed file, replaced file, symlink swap.
  // =========================================================================
  const allOpenOriginalInvokers = [
    ['extractPages', (req) => invoke('extractPages:openOriginal', req, 'crop')],
    ['nativeEditor', (req) => invoke('nativeEditor:openOriginal', req)],
    ['splitPdf', (req) => invoke('splitPdf:openOriginal', req)],
    ['production', (req) => invoke('production:openOriginal', req)],
    ['accessibility', (req) => invoke('accessibility:openOriginal', req)],
    ['properties', (req) => invoke('properties:openOriginal', req)],
    ['formCopy', (req) => invoke('formCopy:openOriginal', req)],
    ['pdfTools', (req) => invoke('pdfTools:run', 'table', { page: 1, original: req })],
    ['pdfTools sanitize', (req) => invoke('pdfTools:run', 'sanitize', { original: req })],
    ['pdfTools compress', (req) => invoke('pdfTools:run', 'compress', { original: req })],
    ['pdfTools pages', (req) => invoke('pdfTools:run', 'pages', { original: req })],
    ['pdfTools ocr', (req) => invoke('pdfTools:run', 'ocr', { original: req })],
    ['docIntel', (req) => invoke('documentIntelligence:openOriginal', req)],
    ['compare', (req) => invoke('comparePages:openOriginal', 'before', req)],
    ['formAuthor', (req) => invoke('formAuthor:openOriginal', req)]
  ]

  for (const [label, run] of allOpenOriginalInvokers) {
    const beforeCalls = engineCalls.length
    // 1. Path the person did not open
    await assert.rejects(() => run(claim(fileUnopened, 0, shaUnopened)), /not opened from your computer/, `${label}: unopened path`)
    // 2. Agent-pushed source
    await assert.rejects(() => run(claim(fileAgent, 0, shaAgent)), /not opened from your computer/, `${label}: agent-pushed source`)
    // 3. Working copy (.wpt-working.pdf & isActiveWorkingCopy) and staging file
    await assert.rejects(() => run(claim(fileWorking, 0, shaWorking)), /working PDF/, `${label}: .wpt-working.pdf`)
    await assert.rejects(() => run(claim(fileActiveWorking, 0, shaActiveWorking)), /working PDF/, `${label}: active working copy`)
    await assert.rejects(() => run(claim(fileStaged, 0, shaStaged)), /working PDF/, `${label}: private stage file`)
    // 4. Image / non-PDF source
    await assert.rejects(() => run(claim(fileImage, 0, shaImage, 1)), /does not come from a PDF/, `${label}: image source`)
    // 5. Invalid / relative / basename / out-of-range page
    await assert.rejects(() => run(claim('Statement.pdf', 0, shaB)), /no verified original/, `${label}: basename`)
    await assert.rejects(() => run(claim(fileB, 9, shaB, 3)), /no verified original/, `${label}: out-of-range page`)
    assert.equal(engineCalls.length, beforeCalls, `${label}: engine was invoked on a refused request`)
  }

  // 6. Changed file (bytes altered in place after open)
  const fileChanged = path.join(folderA, 'Changed.pdf')
  const origChangedBytes = pdfBytes('CHANGED_V1', 3)
  const origChangedSha = sha(origChangedBytes)
  await writeFile(fileChanged, origChangedBytes)
  personOpen(fileChanged)
  await writeFile(fileChanged, pdfBytes('CHANGED_V2', 3))
  for (const [label, run] of allOpenOriginalInvokers) {
    await assert.rejects(() => run(claim(fileChanged, 0, origChangedSha)), /changed since it was added/, `${label}: changed file`)
  }

  // 7. Replaced file (atomic rename to a different inode) — both before open and mid-engine-read!
  const fileReplaced = path.join(folderA, 'Replaced.pdf')
  const repBytes1 = pdfBytes('REP_1', 3)
  const repSha1 = sha(repBytes1)
  await writeFile(fileReplaced, repBytes1)
  personOpen(fileReplaced)
  const repTmp = path.join(folderA, 'Replaced.tmp.pdf')
  await writeFile(repTmp, pdfBytes('REP_2', 3))
  await rename(repTmp, fileReplaced)
  for (const [label, run] of allOpenOriginalInvokers) {
    await assert.rejects(() => run(claim(fileReplaced, 0, repSha1)), /changed since it was added|moved or was replaced/, `${label}: replaced file`)
  }

  // Mid-engine-read replacement test (TOCTOU): file is replaced while engine inspects it.
  const fileMidSwap = path.join(folderA, 'MidSwap.pdf')
  const midBytes1 = pdfBytes('MID_1', 3)
  const midSha1 = sha(midBytes1)
  await writeFile(fileMidSwap, midBytes1)
  personOpen(fileMidSwap)
  engineHook = async () => {
    const tmp = path.join(folderA, 'MidSwap.next.pdf')
    await writeFile(tmp, pdfBytes('MID_2', 3))
    await rename(tmp, fileMidSwap)
    engineHook = null
  }
  await assert.rejects(
    () => invoke('extractPages:openOriginal', claim(fileMidSwap, 0, midSha1), 'crop'),
    /no longer matches the binder’s record/,
    'mid-read replacement must be refused'
  )

  // The Tools menu copies tell the engine which file it must read, so a file swapped in after the
  // last check here is refused by the engine (test_expected_source.py covers that side).
  for (const [kind, extra] of [['sanitize', {}], ['compress', {}], ['ocr', {}], ['pages', {}],
    ['stamp', { footer: { center: 'Page {page}' } }], ['table', { page: 1 }]]) {
    if (kind === 'pages') nextOpenDialog = { canceled: false, filePaths: [folderOut] }
    else nextSaveDialog = { canceled: false, filePath: path.join(folderOut, `pinned-${kind}.${kind === 'table' ? 'xlsx' : 'pdf'}`) }
    await invoke('pdfTools:run', kind, { ...extra, original: claim(fileB, 2, shaB) })
    assert.equal(engineCalls.at(-1).expected_sha256, shaB, `${kind}: the engine was not told which file to read`)
    // And one replaced while the person is choosing where to save never reaches the engine.
    const file = path.join(folderA, `Swap-${kind}.pdf`)
    const bytes = pdfBytes(`SWAP_${kind}`, 3)
    await writeFile(file, bytes)
    personOpen(file)
    const answer = kind === 'pages' ? { canceled: false, filePaths: [folderOut] }
      : { canceled: false, filePath: path.join(folderOut, `swap-${kind}.${kind === 'table' ? 'xlsx' : 'pdf'}`) }
    const swapThenAnswer = async () => {
      const next = path.join(folderA, 'Swap.next.pdf')
      await writeFile(next, pdfBytes(`SWAPPED_${kind}`, 3))
      await rename(next, file)
      return answer
    }
    if (kind === 'pages') nextOpenDialog = swapThenAnswer
    else nextSaveDialog = swapThenAnswer
    await assert.rejects(() => invoke('pdfTools:run', kind, { ...extra, original: claim(file, 0, sha(bytes)) }),
      /changed since it was added|moved or was replaced/, `${kind}: file swapped while saving`)
  }

  // Document Intelligence revokes an openOriginal grant if the file changes later before invoke.
  const fileDiMut = path.join(folderA, 'DiMut.pdf')
  const diMutBytes = pdfBytes('DIMUT_1', 3)
  const diMutSha = sha(diMutBytes)
  await writeFile(fileDiMut, diMutBytes)
  personOpen(fileDiMut)
  await invoke('documentIntelligence:openOriginal', claim(fileDiMut, 0, diMutSha))
  // Mutate BOTH fileB and fileDiMut? Keep fileB intact; instead test on a fresh window sender!
  const mainFrame2 = {}
  const sender2 = Object.assign(new EventEmitter(), { id: 2, mainFrame: mainFrame2, isDestroyed: () => false })
  const event2 = { sender: sender2, senderFrame: mainFrame2 }
  await handlers.get('documentIntelligence:openOriginal')(event2, claim(fileDiMut, 0, diMutSha))
  await writeFile(fileDiMut, pdfBytes('DIMUT_2', 3))
  const diAfterMut = await handlers.get('documentIntelligence:invoke')(event2, {
    tool: 'document_analyze',
    args: { path: native(fileDiMut) }
  })
  assert.equal(diAfterMut.ok, false)
  assert.equal(diAfterMut.error.code, 'STALE_OPEN_ORIGINAL', 'mutated openOriginal grant must be refused')
  assert.match(diAfterMut.error.message, /changed/i)

  // CX50-8: An approved folder cannot substitute for the original's revision.
  diApprovedRoots = [native(folderA)]
  const extract = () => invoke('documentIntelligence:invoke', {
    tool: 'document_tables_extract', args: { path: diSel.path }
  })
  assert.equal((await extract()).ok, true)
  const sentDigest = engineCalls.at(-1).args.expected_sha256
  const engineCount = engineCalls.length
  for (let attempt = 0; attempt < 2; attempt++) {
    const result = await invoke('documentIntelligence:invoke', {
      tool: 'document_tables_extract', args: { path: native(fileDiMut) }
    })
    assert.equal(result.ok, false, 'the approved folder bypassed the changed original')
    assert.match(result.error.message, /changed/i)
  }
  assert.equal(engineCalls.length, engineCount, 'a changed PDF reached the engine')
  assert.equal(sentDigest, shaB)
  diApprovedRoots = []

  // 8. Symlink swap: symlink initially points to target1.pdf when person opens it, then retargeted to target2.pdf.
  const symTarget1 = path.join(folderA, 'SymTarget1.pdf')
  const symTarget2 = path.join(folderA, 'SymTarget2.pdf')
  const symLink = path.join(folderA, 'SymLink.pdf')
  const symBytes1 = pdfBytes('SYM_1', 3)
  const symBytes2 = pdfBytes('SYM_2', 3)
  await writeFile(symTarget1, symBytes1)
  await writeFile(symTarget2, symBytes2)
  let canSymlink = true
  try {
    await symlink(symTarget1, symLink)
  } catch (err) {
    if (process.platform === 'win32' && err && err.code === 'EPERM') {
      canSymlink = false
      console.log('verify-open-document-ipc: symlink swap skipped on Windows without symlink privilege')
    } else {
      throw err
    }
  }
  if (canSymlink) {
    personOpen(symLink)
    await unlink(symLink)
    await symlink(symTarget2, symLink)
    const symSha2 = sha(symBytes2)
    for (const [label, run] of allOpenOriginalInvokers) {
      await assert.rejects(
        () => run(claim(symLink, 0, symSha2)),
        /not opened from your computer|moved or was replaced/,
        `${label}: symlink swap must be refused even with swapped file sha256`
      )
    }
  }

  // =========================================================================
  // OD-5: Choosing a different PDF still works, and a slow earlier choice
  // cannot replace a later choice.
  // =========================================================================
  // Race 1: slow earlier extractPages:openOriginal superseded by a faster extractPages:open
  const gateExtract = makeDeferred()
  const atExtract = makeDeferred()
  engineHook = async (cmd) => {
    if (cmd.path === native(fileA)) {
      engineHook = null
      atExtract.resolve()
      await gateExtract.promise
    }
  }
  const slowExtract = invoke('extractPages:openOriginal', claim(fileA, 1, shaA), 'crop')
  await atExtract.promise
  nextOpenDialog = { canceled: false, filePaths: [fileOther] }
  const fastExtract = await invoke('extractPages:open', 'crop')
  assert.equal(fastExtract.name, 'Other.pdf')
  gateExtract.resolve()
  await assert.rejects(() => slowExtract, /selection changed/i, 'slow extractPages openOriginal must not win')
  await invoke('extractPages:close', fastExtract.sourceId)

  // Race 2: slow earlier documentIntelligence:chooseFile superseded by faster openOriginal
  const gateDi = makeDeferred()
  nextOpenDialog = async () => {
    await gateDi.promise
    return { canceled: false, filePaths: [fileOther] }
  }
  const slowDi = handlers.get('documentIntelligence:chooseFile')(event2)
  const fastDi = await handlers.get('documentIntelligence:openOriginal')(event2, claim(fileA, 1, shaA))
  assert.equal(fastDi.path, native(fileA))
  gateDi.resolve()
  await assert.rejects(() => slowDi, /selection changed/i, 'slow chooseFile must not overwrite later openOriginal')

  // Race 3: slow earlier comparePages:openOriginal superseded by faster comparePages:choose
  const gateCmp = makeDeferred()
  const atCmp = makeDeferred()
  engineHook = async (cmd) => {
    if (cmd.cmd === 'compare_pdf_info' && cmd.path === native(fileA)) {
      engineHook = null
      atCmp.resolve()
      await gateCmp.promise
    }
  }
  const slowCmp = invoke('comparePages:openOriginal', 'before', claim(fileA, 0, shaA))
  await atCmp.promise
  nextOpenDialog = { canceled: false, filePaths: [fileOther] }
  const fastCmp = await invoke('comparePages:choose', 'before')
  assert.equal(fastCmp.name, 'Other.pdf')
  gateCmp.resolve()
  await assert.rejects(() => slowCmp, /selection changed/i, 'slow comparePages openOriginal must not win')

  // Race 4: slow earlier formAuthor:openOriginal superseded by faster formAuthor:choose
  const gateFa = makeDeferred()
  const atFa = makeDeferred()
  engineHook = async (cmd) => {
    if (cmd.cmd === 'extract_info' && cmd.path === native(fileA)) {
      engineHook = null
      atFa.resolve()
      await gateFa.promise
    }
  }
  const slowFa = invoke('formAuthor:openOriginal', claim(fileA, 0, shaA))
  await atFa.promise
  nextOpenDialog = { canceled: false, filePaths: [fileOther] }
  const fastFa = await invoke('formAuthor:choose')
  assert.equal(fastFa.name, 'Other.pdf')
  gateFa.resolve()
  await assert.rejects(() => slowFa, /selection changed/i, 'slow formAuthor openOriginal must not win')
  await invoke('formAuthor:close', fastFa.sourceId)

  // Race 5: slow earlier splitPdf:openOriginal superseded by faster splitPdf:choosePdf
  const gateSplit = makeDeferred()
  const atSplit = makeDeferred()
  engineHook = async (cmd) => {
    if (cmd.cmd === 'split_pdf_info' && cmd.path === native(fileA)) {
      engineHook = null
      atSplit.resolve()
      await gateSplit.promise
    }
  }
  const slowSplit = invoke('splitPdf:openOriginal', claim(fileA, 0, shaA))
  await atSplit.promise
  nextOpenDialog = { canceled: false, filePaths: [fileOther] }
  const fastSplit = await invoke('splitPdf:choosePdf')
  assert.equal(fastSplit.name, 'Other.pdf')
  gateSplit.resolve()
  await assert.rejects(() => slowSplit, /selection changed/i, 'slow splitPdf openOriginal must not win')
  await invoke('splitPdf:close', fastSplit.grantId)

  // Race 6: slow earlier nativeEditor:choosePdf superseded by faster openOriginal
  const gateNe = makeDeferred()
  nextOpenDialog = async () => {
    await gateNe.promise
    return { canceled: false, filePaths: [fileOther] }
  }
  const slowNe = invoke('nativeEditor:choosePdf')
  const fastNe = await invoke('nativeEditor:openOriginal', claim(fileA, 1, shaA))
  assert.equal(fastNe.sha256, shaA)
  gateNe.resolve()
  await assert.rejects(() => slowNe, /selection changed/i, 'slow nativeEditor choosePdf must not win')
  await invoke('nativeEditor:close', fastNe.sourceId)

  console.log('verify-open-document-ipc: all OD-1, OD-2, OD-4, OD-5, OD-6 checks passed')
} finally {
  await rm(root, { recursive: true, force: true })
}
