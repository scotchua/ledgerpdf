/**
 * Document Intelligence: what the person sees is what gets saved, where they said.
 *
 * Runs the real screen component, the real main-process handlers and the real
 * engine together. Only the Electron window and its dialogs are stand-ins.
 *
 * - The Tables tab starts empty: no made-up figures, nothing to save or export.
 * - A corrected table reaches the workbook exactly as shown and is marked corrected.
 * - Extracting again, or changing document or binder page, drops the old correction.
 * - A batch run asks for a folder first. Cancelling writes nothing, and one pick is good for one run.
 * - Engine state goes in the app's own folder, never beside the client's files.
 */
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, realpathSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { buildSync } from 'esbuild'

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ENGINE = path.resolve(APP, '..', 'engine')
const PY = process.env.WPT_PYTHON ??
  path.join(ENGINE, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
const require = createRequire(path.join(APP, 'package.json'))
const React = require('react')

const root = realpathSync.native(mkdtempSync(path.join(os.tmpdir(), 'wpt-docintel-export-')))
const client = path.join(root, 'client')
const agentFolder = path.join(root, 'agent folder')
const saved = path.join(root, 'saved')
const state = path.join(root, 'app data', 'document-intelligence')
for (const dir of [client, agentFolder, saved]) mkdirSync(dir)

function python(code, args = [], input) {
  const run = spawnSync(PY, ['-c', code, ...args], {
    cwd: ENGINE, input, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }
  })
  assert.equal(run.status, 0, run.stderr)
  return run.stdout
}

function bundle(entry, external) {
  const { outputFiles } = buildSync({
    entryPoints: [path.join(APP, 'src', entry)], bundle: true, platform: 'node', format: 'cjs', jsx: 'automatic',
    external, write: false, logLevel: 'silent', absWorkingDir: APP
  })
  return outputFiles[0].text
}

function load(code, stubs = {}) {
  const mod = { exports: {} }
  new Function('require', 'module', 'exports', code)((name) => stubs[name] ?? require(name), mod, mod.exports)
  return mod.exports
}

// ------------------------------------------------------------------ main process
const handlers = new Map()
const event = { sender: {} }
let nextFile = null
let nextSave = null
let nextFolder = null
let folderDialogs = 0
const engineCalls = []

const { registerDocumentIntelligenceIpc } = load(bundle('main/document-intelligence.ts', ['electron']), {
  electron: {
    ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) },
    BrowserWindow: { fromWebContents: () => null },
    shell: { showItemInFolder: () => {} }
  }
})
registerDocumentIntelligenceIpc({
  assertTrusted: () => {},
  runEngine: async (command) => {
    engineCalls.push(command)
    return JSON.parse(python(
      'import json,sys\nfrom workpaper_engine import cli\njson.dump(cli.handle(json.load(sys.stdin)), sys.stdout)', [], JSON.stringify(command)))
  },
  dialog: {
    showOpenDialog: async (options) => {
      const wantsFolder = options.properties.includes('openDirectory')
      if (wantsFolder) folderDialogs += 1
      const pick = wantsFolder ? nextFolder : nextFile
      return pick ? { canceled: false, filePaths: [pick] } : { canceled: true, filePaths: [] }
    },
    showSaveDialog: async () => (nextSave ? { canceled: false, filePath: nextSave } : { canceled: true })
  },
  // An agent folder is approved the whole time. Nothing a person does here may land in it.
  readApprovedRoots: async () => [agentFolder],
  stateDir: () => state
})
const ipc = (channel, payload) => handlers.get(`documentIntelligence:${channel}`)(event, payload)

// ------------------------------------------------------------------ the screen
const { DocumentIntelligenceWorkspace } = load(
  bundle('renderer/src/components/DocumentIntelligence/DocumentIntelligenceWorkspace.tsx', ['react', 'react-dom']))
const editor = load(bundle('renderer/src/components/DocumentIntelligence/table-editor-model.ts', []))

/** Enough of React to run the real component: real state, memory and changed-input effects. */
function mount(Component, props) {
  const slots = []
  let index = 0
  let tree
  let effects = []
  const changed = (a, b) => !a || !b || a.length !== b.length || a.some((v, i) => !Object.is(v, b[i]))
  const slot = (make) => {
    const i = index++
    if (!(i in slots)) slots[i] = make()
    return [slots[i], i]
  }
  const hooks = {
    useState(init) {
      const [, i] = slot(() => (typeof init === 'function' ? init() : init))
      return [slots[i], (next) => {
        const value = typeof next === 'function' ? next(slots[i]) : next
        if (Object.is(value, slots[i])) return
        slots[i] = value
        dirty = true
      }]
    },
    useRef: (init) => slot(() => ({ current: init }))[0],
    useMemo: (fn) => fn(),
    useCallback(fn, deps) {
      const [held] = slot(() => ({ fn, deps }))
      if (changed(held.deps, deps)) Object.assign(held, { fn, deps })
      return held.fn
    },
    useLayoutEffect(fn, deps) { hooks.useEffect(fn, deps) },
    useEffect(fn, deps) {
      const [held] = slot(() => ({ deps: null }))
      if (changed(held.deps, deps)) {
        held.deps = deps
        effects.push(() => { held.cleanup?.(); held.cleanup = fn() })
      }
    }
  }
  let dirty = true
  const settle = () => {
    for (let n = 0; dirty; n++) {
      assert(n < 50, 'the screen never settled')
      dirty = false
      index = 0
      effects = []
      const internals = React.__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE
      const before = internals.H
      internals.H = hooks
      try { tree = Component(props) } finally { internals.H = before }
      effects.forEach((fn) => fn())
    }
  }
  const collect = (match, node, hits) => {
    if (Array.isArray(node)) node.forEach((n) => collect(match, n, hits))
    else if (node && typeof node === 'object') {
      if (match(node)) hits.push(node)
      collect(match, node.props?.children, hits)
    }
    return hits
  }
  const all = (match) => collect(match, tree, [])
  const text = (node) => (Array.isArray(node) ? node.map((n) => text(n)).join('')
    : node && typeof node === 'object' ? text(node.props?.children ?? '')
      : typeof node === 'string' || typeof node === 'number' ? String(node) : '')
  /** Let promises finish, then redraw, until nothing is left to do. */
  const act = async (fn) => {
    await fn?.()
    for (let n = 0; n < 6; n++) {
      await new Promise((resolve) => setImmediate(resolve))
      settle()
    }
  }
  settle()
  return {
    act, all, text: () => text(tree),
    button: (label) => all((n) => n.type === 'button' && text(n).includes(label))[0],
    press: (label) => act(async () => {
      const button = all((n) => n.type === 'button' && text(n).includes(label))[0]
      assert(button, `no "${label}" button`)
      assert(!button.props.disabled, `"${label}" is disabled`)
      button.props.onClick()
      await settledCalls()
    }),
    tab: (name) => act(() => {
      const button = all((n) => n.props?.role === 'tab' && text(n).includes(name))[0]
      assert(button, `no ${name} tab`)
      button.props.onClick()
    }),
    corrector: () => all((n) => typeof n.type === 'function' && n.props?.onExportCorrectedTable)[0],
    set: (changes) => act(() => { props = { ...props, ...changes }; dirty = true })
  }
}

// The question before unsaved corrections are dropped returns focus to the button that raised it.
globalThis.HTMLElement = class {}
globalThis.document = { activeElement: null }

const pending = new Set()
const settledCalls = async () => {
  await new Promise((resolve) => setImmediate(resolve))
  while (pending.size) {
    await Promise.all(pending)
    await new Promise((resolve) => setImmediate(resolve))
  }
}
const track = (promise) => {
  const held = promise.catch(() => {}).finally(() => pending.delete(held))
  pending.add(held)
  return promise
}
const wpt = {
  invokeTool: (tool, args) => track(ipc('invoke', { tool, args })),
  renderPagePngDataUrl: async () => '',
  chooseFile: () => track(ipc('chooseFile')),
  chooseSave: (options) => track(ipc('chooseSave', options)),
  chooseOutputFolder: () => track(ipc('chooseOutputFolder')),
  revealFile: (file) => track(ipc('revealFile', file))
}
const batchFiles = (dir) => readdirSync(dir)
const lastExcel = () => engineCalls.filter((c) => c.tool === 'document_export_excel').at(-1)

try {
  const [first, second] = ['First.pdf', 'Second.pdf'].map((name) => path.join(client, name))
  python(`
import sys
from reportlab.pdfgen.canvas import Canvas
for path, cash in zip(sys.argv[1:], ('$12,400.00', '$77.00')):
    c = Canvas(path, pagesize=(612, 792))
    for i, (a, b) in enumerate((('Account', '2024'), ('Cash', cash), ('Receivables', '$8,175.00'), ('Total', '$20,575.00'))):
        c.drawString(72, 700 - 20 * i, a)
        c.drawRightString(420, 700 - 20 * i, b)
        c.line(72, 696 - 20 * i, 430, 696 - 20 * i)
    c.save()
`, [first, second])

  const view = mount(DocumentIntelligenceWorkspace, { client: wpt, initialTab: 'tables', activeBinderPageId: 'page-1' })

  // Nothing made up, and nothing to save or export, before a table is read.
  assert.match(view.text(), /No table yet/)
  assert.doesNotMatch(view.text(), /310,400|355,200|Sample/i)
  assert.equal(view.corrector(), undefined)
  nextFile = first
  await view.press('Choose Document')
  assert.equal(view.corrector(), undefined, 'choosing a document alone must not show a table')

  const extract = async () => {
    await view.tab('Table Extraction')
    await view.press('Extract Tables')
    assert(view.corrector(), `no table was read: ${view.text()}`)
  }
  const correct = async (edits) => {
    const { initialMatrix, headerRowCount, tableId, pageIndex } = view.corrector().props
    let edited = editor.createInitialTableEditorState(initialMatrix, { headerRowCount, tableId, pageIndex })
    for (const [r, c, value] of edits) edited = editor.editCellValue(edited, r, c, value)
    await view.act(() => view.corrector().props.onStateChange(edited))
    return edited.config.matrix
  }
  const saveTable = async (target) => {
    await view.act(() => view.corrector().props.onExportCorrectedTable(editor.toPublicTableConfig(
      editor.createInitialTableEditorState(view.corrector().props.initialMatrix).config)))
    nextSave = target
    await view.press('Choose Destination')
    await view.press('Preview Export')
    await view.press('Confirm & Write')
    assert(existsSync(target), view.text())
    return JSON.parse(python(`
import json, sys, openpyxl
book = openpyxl.load_workbook(sys.argv[1])
json.dump({s.title: [[c.value for c in row] for row in s.iter_rows()] for s in book}, sys.stdout)
`, [target]))
  }

  // Typed corrections reach the workbook, and the workbook says so.
  await extract()
  const shown = await correct([[1, 1, '99,999.00'], [2, 0, '=Receivables'], [2, 1, '(1,200.50)'], [3, 0, '00123']])
  assert.equal(shown[1][1], '99,999.00')
  await view.tab('Conversion Hub')
  assert.match(view.text(), /Your table corrections are not in this export/)
  await view.tab('Table Extraction')
  const book = await saveTable(path.join(saved, 'corrected.xlsx'))
  assert.deepEqual(book['Corrected table'], [['Account', '2024'], ['Cash', 99999], ['=Receivables', -1200.5], ['00123', 20575]])
  assert.equal(book['About this table'][0][1], 'Corrected by a person')
  assert.deepEqual(lastExcel().args.corrected_table.matrix, shown)

  // Editing after a preview withdraws the preview, so an older version can never be written.
  nextSave = path.join(saved, 'second.xlsx')
  await view.press('Choose Destination')
  await view.press('Preview Export')
  assert(view.button('Confirm & Write'))
  await view.tab('Table Extraction')
  await correct([[1, 1, '5.00']])
  await view.tab('Conversion Hub')
  assert.equal(view.button('Confirm & Write'), undefined)
  assert(!existsSync(nextSave))

  // Extracting again drops the correction and the choice to export it.
  await view.tab('Table Extraction')
  await view.press('Extract Tables')
  assert.match(view.text(), /Your corrections to the table are not exported yet/)
  await view.press('Continue without exporting')
  assert.equal(view.corrector().props.initialMatrix[1][1], '$12,400.00')
  assert.equal(view.corrector().props.initialState, undefined)
  await view.tab('Conversion Hub')
  assert.doesNotMatch(view.text(), /Your table corrections/)
  const chosen = () => view.all((n) => n.props?.type === 'radio').map((n) => n.props.checked)
  assert.deepEqual(chosen(), [true, false], 'a new extraction goes back to exporting the whole document')

  // Corrections already written to a file are not unsaved, so nothing asks.
  await view.tab('Table Extraction')
  await correct([[1, 1, '3.00']])
  await saveTable(path.join(saved, 'third.xlsx'))
  await view.tab('Table Extraction')
  await view.press('Extract Tables')
  assert.doesNotMatch(view.text(), /not exported yet/)
  assert.equal(view.corrector().props.initialState, undefined)

  // Changing the document drops it too, so one file's figures can never be saved as another's.
  await view.tab('Table Extraction')
  await correct([[1, 1, '1.00']])
  nextFile = second
  await view.press('Choose a different PDF')
  await view.press('Continue without exporting')
  assert.match(view.text(), /No table yet/)
  await view.tab('Conversion Hub')
  assert.deepEqual(chosen(), [], 'no table is offered for export after the document changed')

  // So does moving to another binder page.
  await extract()
  await correct([[1, 1, '2.00']])
  await view.set({ activeBinderPageId: 'page-2' })
  assert.equal(view.corrector(), undefined)

  // The main process checks the table itself.
  for (const corrected_table of [{ matrix: [['a', 'b'], ['c']], header_row_count: 0 }, { matrix: [], header_row_count: 0 }, 'x',
    { matrix: [['a']], header_row_count: 5 }, { matrix: [['a']], header_row_count: 0, extra: 1 }]) {
    const calls = engineCalls.length
    const refused = await ipc('invoke', { tool: 'document_export_excel', args: { path: second, output_path: nextSave, corrected_table } })
    assert.equal(refused.error?.code, 'CORRECTED_TABLE_INVALID')
    assert.equal(engineCalls.length, calls, 'a bad table must never reach the engine')
  }

  // A batch run asks first. Cancelling writes nothing.
  await view.tab('Batch Dashboard')
  let calls = engineCalls.length
  nextFolder = null
  await view.press('Run Accounting Pipeline Recipe')
  assert.equal(folderDialogs, 1)
  assert.match(view.text(), /No batch files were written/)
  assert.equal(engineCalls.length, calls)

  // A pick makes one new folder there. Files already in the chosen folder are never touched.
  nextFolder = saved
  const before = batchFiles(saved)
  await view.press('Run Accounting Pipeline Recipe')
  const made = batchFiles(saved).filter((name) => !before.includes(name))
  assert.equal(made.length, 1, view.text())
  assert.match(made[0], /^LedgerPDF batch \d{4}-\d\d-\d\d \d{6}$/)
  assert(existsSync(path.join(saved, made[0], 'accounting_pipeline_summary.json')))
  assert.match(view.text(), /Batch files are in/)

  // The same pick cannot be used again, and a folder nobody picked is refused.
  calls = engineCalls.length
  for (const output_dir of [path.join(saved, made[0]), path.join(agentFolder, 'out'), saved]) {
    const refused = await ipc('invoke', { tool: 'document_batch_submit', args: { paths: [second], output_dir } })
    assert.equal(refused.error?.code, 'OUTPUT_FOLDER_REQUIRED')
  }
  assert.equal(engineCalls.length, calls)

  // State went to the app's folder. The client's and the agent's folders are as they were.
  assert(engineCalls.every((c) => c.state_dir === state))
  assert(existsSync(state))
  assert.deepEqual(readdirSync(client).sort(), ['First.pdf', 'Second.pdf'])
  assert.deepEqual(readdirSync(agentFolder), [])
  console.log('verify-document-intelligence-export: PASS')
} finally {
  rmSync(root, { recursive: true, force: true })
}
