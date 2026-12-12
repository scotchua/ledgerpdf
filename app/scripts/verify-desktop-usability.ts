/**
 * Desktop usability, keyboard access, modal isolation and native menu checks.
 * Headless verification using synthetic PDFs and pure modules only.
 *
 *   npm run verify:desktop-usability
 */
import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import type { MenuItemConstructorOptions } from 'electron'
import { buildAppMenuTemplate } from '../src/main/app-menu'
import { APP_MENU_ACTIONS, isAppMenuAction, type AppMenuAction } from '../src/shared/menu-actions'
import { dialogKeyHandler } from '../src/renderer/src/dialog-focus'
import {
  desktopShortcutGroups,
  isBinderModalOpen,
  isPrintShortcut,
  isRedoShortcut,
  isShortcutsHelpKey,
  isUndoShortcut,
  resolvePageNavigationKey,
  thumbnailContextTargetIds,
  type BinderModalState,
  type KeyEventLike
} from '../src/renderer/src/keyboard-shortcuts'
import { findTypeaheadItem } from '../src/renderer/src/components/PdfToolsMenu'

const results: Array<[string, boolean]> = []
const check = (name: string, ok: boolean): void => {
  results.push([name, ok])
}

const key = (
  k: string,
  mods: Partial<Omit<KeyEventLike, 'key'>> = {}
): KeyEventLike => ({
  key: k,
  shiftKey: false,
  ctrlKey: false,
  metaKey: false,
  altKey: false,
  ...mods
})

// ---- 1. Modal isolation covers every overlay, including ReviewCenter, AgentAccessPanel, StampCopyDialog, TableExportDialog
const noModals: BinderModalState = {
  registerSnapshot: false,
  editCopyOpen: false,
  noteCopyOpen: false,
  highlightCopyOpen: false,
  replyCopyOpen: false,
  compareOpen: false,
  accessibilityOpen: false,
  documentPropertiesOpen: false,
  formCopyOpen: false,
  formAuthorOpen: false,
  extractOpen: false,
  grandTotalOpen: false,
  sendPreflightOpen: false,
  initialsPrompt: false,
  reviewOpen: false,
  agentPanelOpen: false,
  stampCopyOpen: false,
  tableExportOpen: false,
  locateChoices: false,
  shortcutsOpen: false
}
check('isBinderModalOpen is false when no modal or drawer is open', !isBinderModalOpen(noModals))
const allFlagsBlock = (Object.keys(noModals) as Array<keyof BinderModalState>).every((flag) =>
  isBinderModalOpen({ ...noModals, [flag]: true })
)
check('every one of the 20 modal/drawer flags blocks binder keyboard shortcuts', allFlagsBlock)

// ---- 2. Windows & macOS shortcut parity (Undo/Redo, Print, Shortcuts help, Page navigation)
check(
  'Redo recognizes Ctrl+Y (Windows), Ctrl+Shift+Z and Cmd+Shift+Z, and ignores Alt/Cmd+Y',
  isRedoShortcut(key('y', { ctrlKey: true })) &&
    isRedoShortcut(key('Y', { ctrlKey: true })) &&
    isRedoShortcut(key('z', { ctrlKey: true, shiftKey: true })) &&
    isRedoShortcut(key('Z', { metaKey: true, shiftKey: true })) &&
    !isRedoShortcut(key('y', { metaKey: true })) &&
    !isRedoShortcut(key('y', { ctrlKey: true, altKey: true })) &&
    !isRedoShortcut(key('y', { ctrlKey: true, shiftKey: true })) &&
    !isRedoShortcut(key('z', { ctrlKey: true }))
)
check(
  'Undo recognizes Cmd/Ctrl+Z without Shift/Alt',
  isUndoShortcut(key('z', { ctrlKey: true })) &&
    isUndoShortcut(key('Z', { metaKey: true })) &&
    !isUndoShortcut(key('z', { ctrlKey: true, shiftKey: true })) &&
    !isUndoShortcut(key('z', { ctrlKey: true, altKey: true }))
)
check(
  'Print recognizes Cmd/Ctrl+P without Shift/Alt',
  isPrintShortcut(key('p', { ctrlKey: true })) &&
    isPrintShortcut(key('P', { metaKey: true })) &&
    !isPrintShortcut(key('p', { ctrlKey: true, shiftKey: true })) &&
    !isPrintShortcut(key('p'))
)
check(
  'Shortcuts help recognizes ? and Cmd/Ctrl+/ without Alt',
  isShortcutsHelpKey(key('?', { shiftKey: true })) &&
    isShortcutsHelpKey(key('?')) &&
    isShortcutsHelpKey(key('/', { ctrlKey: true })) &&
    isShortcutsHelpKey(key('/', { metaKey: true })) &&
    !isShortcutsHelpKey(key('/', { ctrlKey: true, altKey: true })) &&
    !isShortcutsHelpKey(key('/'))
)
check(
  'Page navigation resolves PageUp, PageDown, Home and End and ignores modified keys',
  resolvePageNavigationKey(key('PageDown')) === 'next' &&
    resolvePageNavigationKey(key('PageUp')) === 'prev' &&
    resolvePageNavigationKey(key('Home')) === 'first' &&
    resolvePageNavigationKey(key('End')) === 'last' &&
    resolvePageNavigationKey(key('PageDown', { ctrlKey: true })) === null &&
    resolvePageNavigationKey(key('Home', { shiftKey: true })) === null &&
    resolvePageNavigationKey(key('ArrowDown')) === null
)
check(
  'Shortcut reference renders platform-appropriate Windows and macOS labels',
  desktopShortcutGroups(false).some((g) => g.items.some((i) => i.keys.includes('Ctrl+Y'))) &&
    desktopShortcutGroups(true).some((g) => g.items.some((i) => i.keys.includes('⌘P')))
)

// ---- 3. Native OS application menu bar (macOS + Windows, packaged vs dev)
function flattenMenu(items: MenuItemConstructorOptions[]): MenuItemConstructorOptions[] {
  return items.flatMap((entry) => [
    entry,
    ...(Array.isArray(entry.submenu) ? flattenMenu(entry.submenu) : [])
  ])
}

for (const platform of ['darwin', 'win32'] as const) {
  const fired: AppMenuAction[] = []
  const prodTemplate = buildAppMenuTemplate({ platform, isDev: false, onAction: (a) => fired.push(a) })
  const prodFlat = flattenMenu(prodTemplate)
  const prodRoles = new Set(prodFlat.map((i) => i.role).filter(Boolean))
  check(
    `${platform} packaged menu omits reload, forceReload and toggleDevTools`,
    !prodRoles.has('reload') && !prodRoles.has('forceReload') && !prodRoles.has('toggleDevTools')
  )
  check(
    `${platform} packaged menu keeps native Edit clipboard roles (cut, copy, paste, selectAll)`,
    prodRoles.has('cut') && prodRoles.has('copy') && prodRoles.has('paste') && prodRoles.has('selectAll')
  )
  const customWithAccel = prodFlat.filter((i) => typeof i.click === 'function' && i.accelerator)
  check(
    `${platform} custom menu actions use registerAccelerator: false so input/modal guards stay authoritative`,
    customWithAccel.length > 0 && customWithAccel.every((i) => i.registerAccelerator === false)
  )
  for (const entry of prodFlat) {
    if (typeof entry.click === 'function') {
      entry.click({} as never, undefined, {} as never)
    }
  }
  check(
    `${platform} menu dispatches every defined AppMenuAction`,
    APP_MENU_ACTIONS.every((action) => fired.includes(action)) && fired.every((a) => isAppMenuAction(a))
  )

  const devFlat = flattenMenu(buildAppMenuTemplate({ platform, isDev: true, onAction: () => {} }))
  const devRoles = new Set(devFlat.map((i) => i.role).filter(Boolean))
  check(
    `${platform} dev menu retains reload and toggleDevTools`,
    devRoles.has('reload') && devRoles.has('toggleDevTools')
  )
}
check(
  'macOS template includes the LedgerPDF app menu and Windows omits it',
  buildAppMenuTemplate({ platform: 'darwin', isDev: false, onAction: () => {} })[0]?.label === 'LedgerPDF' &&
    buildAppMenuTemplate({ platform: 'win32', isDev: false, onAction: () => {} })[0]?.label === 'File'
)

// ---- 4. PdfToolsMenu type-ahead navigation
const sampleTools = [
  'Compare pages…',
  'Fill a form…',
  'Paste as a new page',
  'Print…',
  'Redact a copy…'
]
check(
  'PdfToolsMenu type-ahead finds, cycles and wraps matching items case-insensitively',
  findTypeaheadItem(sampleTools, -1, 'p') === 2 &&
    findTypeaheadItem(sampleTools, 2, 'P') === 3 &&
    findTypeaheadItem(sampleTools, 3, 'p') === 2 &&
    findTypeaheadItem(sampleTools, 0, 'z') === null &&
    findTypeaheadItem(sampleTools, 0, ' ') === null &&
    findTypeaheadItem(sampleTools, 0, 'Enter') === null
)

// ---- 5. Dialog key isolation prevents Backspace/Delete from reaching binder behind modal
{
  let escaped = 0
  const handler = dialogKeyHandler({
    root: { querySelectorAll: () => [], focus: () => {} },
    active: () => null,
    onEscape: () => {
      escaped += 1
    }
  })
  const leaks: string[] = []
  for (const k of ['Backspace', 'Delete', '[', ']', 't', 'c']) {
    let stopped = false
    handler({
      key: k,
      shiftKey: false,
      ctrlKey: false,
      metaKey: false,
      altKey: false,
      isComposing: false,
      preventDefault: () => {},
      stopPropagation: () => {
        stopped = true
      }
    })
    if (!stopped) leaks.push(k)
  }
  let escStopped = false
  handler({
    key: 'Escape',
    shiftKey: false,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    isComposing: false,
    preventDefault: () => {},
    stopPropagation: () => {
      escStopped = true
    }
  })
  check('dialogKeyHandler stops Backspace/Delete/tool keys and handles Escape cleanly',
    leaks.length === 0 && escaped === 1 && escStopped)
}

// ---- 6. Synthetic 3-page PDF fixture + ThumbnailRail context-menu target resolution
{
  const tmpDir = mkdtempSync(path.join(os.tmpdir(), 'ledgerpdf-usability-synth-'))
  try {
    const synthPdfPath = path.join(tmpDir, 'synthetic-3page.pdf')
    const synthPdf = [
      '%PDF-1.4',
      '1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj',
      '2 0 obj << /Type /Pages /Kids [3 0 R 4 0 R 5 0 R] /Count 3 >> endobj',
      '3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >> endobj',
      '4 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >> endobj',
      '5 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >> endobj',
      '%%EOF'
    ].join('\n')
    writeFileSync(synthPdfPath, synthPdf, 'utf8')
    const raw = readFileSync(synthPdfPath, 'utf8')
    const pageMatches = raw.match(/\/Type \/Page\b/g) ?? []
    assert.equal(pageMatches.length, 3)

    const pageIds = ['pg_1', 'pg_2', 'pg_3']
    const multi = new Set(['pg_1', 'pg_3'])
    check(
      'thumbnail context menu acts on full multi-selection when right-clicking a selected page',
      JSON.stringify(thumbnailContextTargetIds(pageIds, multi, 'pg_3')) === JSON.stringify(['pg_1', 'pg_3'])
    )
    check(
      'thumbnail context menu acts on single page when right-clicking an unselected page',
      JSON.stringify(thumbnailContextTargetIds(pageIds, multi, 'pg_2')) === JSON.stringify(['pg_2'])
    )
    check(
      'thumbnail context menu returns empty list for unknown page id',
      thumbnailContextTargetIds(pageIds, multi, 'pg_missing').length === 0
    )
  } finally {
    rmSync(tmpDir, { recursive: true, force: true })
  }
}

// ---- 7. Source wiring assertions across main, preload and renderer
const appRoot = path.resolve(__dirname, '..')
const mainSrc = readFileSync(path.join(appRoot, 'src/main/index.ts'), 'utf8')
const preloadSrc = readFileSync(path.join(appRoot, 'src/preload/index.ts'), 'utf8')
const appSrc = readFileSync(path.join(appRoot, 'src/renderer/src/App.tsx'), 'utf8')
const reviewSrc = readFileSync(path.join(appRoot, 'src/renderer/src/components/ReviewCenter.tsx'), 'utf8')
const agentSrc = readFileSync(path.join(appRoot, 'src/renderer/src/components/AgentAccessPanel.tsx'), 'utf8')
const stampSrc = readFileSync(path.join(appRoot, 'src/renderer/src/components/StampCopyDialog.tsx'), 'utf8')
const tableSrc = readFileSync(path.join(appRoot, 'src/renderer/src/components/TableExportDialog.tsx'), 'utf8')
const railSrc = readFileSync(path.join(appRoot, 'src/renderer/src/components/ThumbnailRail.tsx'), 'utf8')

check(
  'main process installs buildAppMenuTemplate via Menu.setApplicationMenu and preload exposes onMenuAction',
  mainSrc.includes('Menu.setApplicationMenu(') &&
    mainSrc.includes('buildAppMenuTemplate(') &&
    preloadSrc.includes('onMenuAction:')
)
check(
  'App.tsx wires isBinderModalOpen, isRedoShortcut, isPrintShortcut, isShortcutsHelpKey, ShortcutsDialog and onMenuAction',
  appSrc.includes('isBinderModalOpen(') &&
    appSrc.includes('isRedoShortcut(') &&
    appSrc.includes('isPrintShortcut(') &&
    appSrc.includes('isShortcutsHelpKey(') &&
    appSrc.includes('<ShortcutsDialog') &&
    appSrc.includes('window.wpt.onMenuAction')
)
check(
  'AgentAccessPanel, StampCopyDialog, TableExportDialog and ReviewCenter isolate keyboard events',
  agentSrc.includes('dialogKeyHandler(') &&
    stampSrc.includes('dialogKeyHandler(') &&
    tableSrc.includes('dialogKeyHandler(') &&
    reviewSrc.includes('event.stopPropagation()')
)
check(
  'ThumbnailRail exposes right-click context menu for page rotate and delete',
  railSrc.includes('onContextMenu=') && railSrc.includes('className="thumb-context-menu"')
)

let failed = 0
for (const [name, ok] of results) {
  if (!ok) failed += 1
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}`)
}
if (failed) {
  console.error(`${failed} desktop usability check(s) failed`)
  process.exit(1)
}
console.log(`PASS desktop usability: ${results.length} checks`)
