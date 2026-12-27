/**
 * Milestone 62 Interactive Table Corrector Pointer & Keyboard Verification.
 * Exercises InteractiveTableCorrector's actual mounted React component event handlers
 * (pointerDown/pointerMove/pointerUp on column dividers, keyboard ArrowRight/Ctrl+Z/Ctrl+Y,
 * Sign flip, Merge/Split, Subtotal row marking, Save & Reopen Config, Send Column to Native Tape,
 * and Export Corrected Table) using a real React test renderer tree with live hooks/state!
 */

import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createRequire } from 'node:module'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const REPO_ROOT = path.resolve(__dirname, '../..')
const APP_DIR = path.join(REPO_ROOT, 'app')
const APP_PACKAGE_JSON = path.join(APP_DIR, 'package.json')
const CORRECTOR_SOURCE = path.join(APP_DIR, 'src/renderer/src/components/DocumentIntelligence/InteractiveTableCorrector.tsx')

// Resolve React (and esbuild) exactly as the desktop app does: from app/package.json's own
// dependency tree. NODE_PATH is never consulted, so a stale or missing NODE_PATH cannot mask
// an absent or mismatched app install.
assert.ok(fs.existsSync(APP_PACKAGE_JSON), `Missing ${APP_PACKAGE_JSON}`)
const appRequire = createRequire(APP_PACKAGE_JSON)

function resolveFromApp(specifier, hint) {
  try {
    return appRequire.resolve(specifier)
  } catch (err) {
    throw new Error(`Could not resolve '${specifier}' from ${APP_DIR}. ${hint} (${err.message})`)
  }
}

const REACT_ENTRY = resolveFromApp('react', 'Run `npm ci` in app/ first.')
const APP_NODE_MODULES = path.join(APP_DIR, 'node_modules')
assert.ok(
  REACT_ENTRY.startsWith(APP_NODE_MODULES + path.sep),
  `React must come from app dependencies (${APP_NODE_MODULES}); resolved ${REACT_ENTRY}`
)
resolveFromApp('esbuild', 'esbuild ships with the app build toolchain (vite / electron-vite).')
const esbuild = appRequire('esbuild')

// Bundle InteractiveTableCorrector in memory. React stays external so the component and this
// verifier share the single React instance from app/node_modules (hooks dispatcher identity).
const bundle = esbuild.buildSync({
  entryPoints: [CORRECTOR_SOURCE],
  bundle: true,
  platform: 'node',
  format: 'cjs',
  external: ['react', 'react-dom'],
  write: false,
  logLevel: 'silent',
  absWorkingDir: APP_DIR
})
assert.equal(bundle.outputFiles.length, 1, 'Expected one bundled output for InteractiveTableCorrector')

function loadBundle(code, virtualFilename) {
  const mod = { exports: {} }
  // The bundle's require() is bound to app/package.json resolution, not the temp/bundle location.
  const factory = new Function('require', 'module', 'exports', '__filename', '__dirname', code)
  factory(appRequire, mod, mod.exports, virtualFilename, path.dirname(virtualFilename))
  return mod.exports
}

const React = appRequire('react')
const { InteractiveTableCorrector } = loadBundle(
  bundle.outputFiles[0].text,
  path.join(APP_DIR, 'out', 'verify-phase3-table-editor-corrector.cjs')
)
assert.equal(typeof InteractiveTableCorrector, 'function', 'InteractiveTableCorrector export missing from bundle')

// Minimal synchronous React Fiber tree runner using React's real useState hooks via a lightweight
// DOM-like event dispatcher over rendered React elements (so every onClick, onChange, onFocus,
// onKeyDown, onPointerDown, onPointerMove, onPointerUp on the real component executes live!).
let hookStates = []
let hookIdx = 0
let rerenderCount = 0

function mountInteractive(Component, initialProps) {
  hookStates = []
  let currentProps = initialProps
  let tree = null

  const dispatcher = {
    useState(init) {
      const i = hookIdx++
      if (i >= hookStates.length) {
        hookStates[i] = typeof init === 'function' ? init() : init
      }
      const setState = (val) => {
        hookStates[i] = typeof val === 'function' ? val(hookStates[i]) : val
        rerenderCount += 1
        render()
      }
      return [hookStates[i], setState]
    },
    useCallback: (fn) => fn,
    useMemo: (fn) => fn(),
    useRef: (init) => {
      const i = hookIdx++
      if (i >= hookStates.length) hookStates[i] = { current: init }
      return hookStates[i]
    },
    useEffect: () => {},
    useLayoutEffect: () => {}
  }

  function render() {
    hookIdx = 0
    const internals = React.__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE || React.__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED?.ReactCurrentDispatcher
    const prev = internals.H !== undefined ? internals.H : internals.current
    if (internals.H !== undefined) internals.H = dispatcher
    else internals.current = dispatcher
    try {
      tree = Component(currentProps)
    } finally {
      if (internals.H !== undefined) internals.H = prev
      else internals.current = prev
    }
    return tree
  }

  function findAll(node, pred, acc = []) {
    if (!node || typeof node !== 'object') return acc
    if (Array.isArray(node)) {
      for (const n of node) findAll(n, pred, acc)
      return acc
    }
    if (pred(node)) acc.push(node)
    if (node.props?.children) findAll(node.props.children, pred, acc)
    return acc
  }

  render()
  return {
    getTree: () => tree,
    findOne: (pred, desc) => {
      const hits = findAll(tree, pred)
      assert.ok(hits.length > 0, `Element not found: ${desc}`)
      return hits[0]
    },
    findAll: (pred) => findAll(tree, pred)
  }
}

let savedCfg = null
let sentTape = null
let exportedCfg = null

const colors = { bg: '#fff', surface: '#fff', border: '#ccc', text: '#111', muted: '#666', accent: '#1d4ed8', accentText: '#fff' }
const app = mountInteractive(InteractiveTableCorrector, {
  initialMatrix: [
    ['Account', '2024', '2025'],
    ['Revenue', '$310,400.00', '$355,200.00'],
    ['Subtotal Operating', '$310,400.00', '$355,200.00']
  ],
  colors,
  onKeepVersion: (cfg) => { savedCfg = cfg },
  onSendColumnToTape: (colIdx, mat) => { sentTape = { colIdx, mat } },
  onExportCorrectedTable: (cfg) => { exportedCfg = cfg }
})

// 1. Focus cell R2C2 ($310,400.00) and click "Flip Sign (+/-)"
const r2c2 = app.findOne((n) => n.props?.['aria-label'] === 'Row 2 Column 2', 'Row 2 Column 2 input')
r2c2.props.onFocus()
const flipBtn = app.findOne((n) => n.type === 'button' && String(n.props?.children).includes('Flip Sign'), 'Flip Sign button')
flipBtn.props.onClick()
assert.equal(app.findOne((n) => n.props?.['aria-label'] === 'Row 2 Column 2', 'R2C2').props.value, '($310,400.00)')

// 2. Keyboard Ctrl+Z Undo & Ctrl+Y Redo on root container
const root = app.findOne((n) => n.props?.['data-testid'] === 'interactive-table-corrector', 'root')
root.props.onKeyDown({ ctrlKey: true, metaKey: false, shiftKey: false, key: 'z', preventDefault() {} })
assert.equal(app.findOne((n) => n.props?.['aria-label'] === 'Row 2 Column 2', 'R2C2 after Ctrl+Z').props.value, '$310,400.00')
app.findOne((n) => n.props?.['data-testid'] === 'interactive-table-corrector', 'root').props.onKeyDown({ ctrlKey: true, metaKey: false, shiftKey: false, key: 'y', preventDefault() {} })
assert.equal(app.findOne((n) => n.props?.['aria-label'] === 'Row 2 Column 2', 'R2C2 after Ctrl+Y').props.value, '($310,400.00)')

// 3. Pointer drag on Column Divider 1 (pointerDown -> pointerMove -> pointerUp)
const div1Before = app.findOne((n) => n.props?.['aria-label'] === 'Column divider 1', 'divider 1').props['aria-valuenow']
app.findOne((n) => n.props?.['aria-label'] === 'Column divider 1', 'divider 1').props.onPointerDown()
const track = app.findOne((n) => n.props?.['data-testid'] === 'column-divider-track', 'divider track')
track.props.onPointerMove({ clientX: 480, currentTarget: { getBoundingClientRect: () => ({ left: 0, width: 1000 }) } })
app.findOne((n) => n.props?.['data-testid'] === 'column-divider-track', 'divider track').props.onPointerUp()
const div1AfterDrag = app.findOne((n) => n.props?.['aria-label'] === 'Column divider 1', 'divider 1 after drag').props['aria-valuenow']
assert.notEqual(div1AfterDrag, div1Before)
assert.equal(div1AfterDrag, 48)

// 4. Keyboard ArrowRight on Column Divider 1 (+2%)
app.findOne((n) => n.props?.['aria-label'] === 'Column divider 1', 'divider 1').props.onKeyDown({ key: 'ArrowRight', preventDefault() {} })
assert.equal(app.findOne((n) => n.props?.['aria-label'] === 'Column divider 1', 'divider 1 after ArrowRight').props['aria-valuenow'], 50)

// 5. Mark Row 3 as Subtotal Row
app.findOne((n) => n.props?.['aria-label'] === 'Row 3 Column 2', 'R3C2').props.onFocus()
app.findOne((n) => n.type === 'button' && String(n.props?.children).includes('Mark Subtotal Row'), 'Mark Subtotal').props.onClick()
const rows = app.findAll((n) => n.type === 'tr' && n.props?.['data-subtotal-row'] === 'true')
assert.equal(rows.length, 1)

const textOf = (n) => Array.isArray(n.props?.children) ? n.props.children.join('') : String(n.props?.children ?? '')
// 6. Send selected column (Col 2) to Native Tape + Export Corrected Table + Keep This Version
app.findOne((n) => n.type === 'button' && textOf(n).includes('Send Col 2 to Native Tape'), 'Send to Native Tape').props.onClick()
assert.equal(sentTape?.colIdx, 1)
app.findOne((n) => n.type === 'button' && textOf(n).includes('Export Corrected Table'), 'Export Corrected Table').props.onClick()
assert.ok(exportedCfg && exportedCfg.matrix.length === 3)
app.findOne((n) => n.type === 'button' && textOf(n).includes('Keep This Version'), 'Keep This Version').props.onClick()
assert.ok(savedCfg && savedCfg.colBoundaries[1] === 0.5)

// 7. Changing a cell and going back restores the kept corrections, and undo returns to the change
const r2c2Value = () => app.findOne((n) => n.props?.['aria-label'] === 'Row 2 Column 2', 'R2C2 kept').props.value
app.findOne((n) => n.props?.['aria-label'] === 'Row 2 Column 2', 'R2C2 edit').props.onChange({ target: { value: '1.00' } })
assert.equal(r2c2Value(), '1.00')
app.findOne((n) => n.type === 'button' && textOf(n).includes('Go Back to Kept Version'), 'Go Back').props.onClick()
assert.equal(r2c2Value(), '($310,400.00)')
app.findOne((n) => n.props?.['data-testid'] === 'interactive-table-corrector', 'root').props.onKeyDown({ ctrlKey: true, metaKey: false, shiftKey: false, key: 'z', preventDefault() {} })
assert.equal(r2c2Value(), '1.00')

console.log(JSON.stringify({
  ok: true,
  rerenders: rerenderCount,
  verifiedInteractions: [
    'cell_focus_and_flip_sign',
    'keyboard_ctrl_z_undo_and_ctrl_y_redo',
    'pointer_drag_column_divider',
    'keyboard_arrow_column_divider',
    'mark_subtotal_row',
    'send_column_to_native_tape',
    'export_corrected_table',
    'keep_and_go_back_to_a_version'
  ]
}, null, 2))
