/**
 * Pure desktop keyboard-routing rules and shortcut reference data.
 *
 * Kept free of React and DOM globals so modal isolation, Windows/macOS
 * shortcut parity and page navigation can be verified headlessly.
 */

export interface BinderModalState {
  registerSnapshot: boolean
  editCopyOpen: boolean
  nativeEditorOpen?: boolean
  noteCopyOpen: boolean
  highlightCopyOpen: boolean
  replyCopyOpen: boolean
  compareOpen: boolean
  docIntelOpen?: boolean
  productionOpen?: boolean
  splitPdfOpen?: boolean
  accessibilityOpen: boolean
  documentPropertiesOpen: boolean
  formCopyOpen: boolean
  formAuthorOpen: boolean
  extractOpen: boolean
  grandTotalOpen: boolean
  sendPreflightOpen: boolean
  initialsPrompt: boolean
  reviewOpen: boolean
  agentPanelOpen: boolean
  stampCopyOpen: boolean
  tableExportOpen: boolean
  pdfCopyOpen: boolean
  locateChoices: boolean
  shortcutsOpen: boolean
  printPreflightOpen?: boolean
  pdfAExportOpen?: boolean
  textRedactionOpen?: boolean
  commentExchangeOpen?: boolean
  signatureOpen?: boolean
}

export interface KeyEventLike {
  key: string
  shiftKey: boolean
  ctrlKey: boolean
  metaKey: boolean
  altKey: boolean
}

/**
 * True whenever any modal dialog, workspace or review drawer owns the keyboard.
 * Binder shortcuts (especially Backspace/Delete, [ ], tool letters and undo)
 * must never act on the binder behind an open overlay.
 */
export function isBinderModalOpen(modals: BinderModalState): boolean {
  return (
    modals.registerSnapshot ||
    modals.editCopyOpen ||
    Boolean(modals.nativeEditorOpen) ||
    modals.noteCopyOpen ||
    modals.highlightCopyOpen ||
    modals.replyCopyOpen ||
    modals.compareOpen ||
    Boolean(modals.docIntelOpen) ||
    Boolean(modals.productionOpen) ||
    Boolean(modals.splitPdfOpen) ||
    modals.accessibilityOpen ||
    modals.documentPropertiesOpen ||
    modals.formCopyOpen ||
    modals.formAuthorOpen ||
    modals.extractOpen ||
    modals.grandTotalOpen ||
    modals.sendPreflightOpen ||
    modals.initialsPrompt ||
    modals.reviewOpen ||
    modals.agentPanelOpen ||
    modals.stampCopyOpen ||
    modals.tableExportOpen ||
    modals.pdfCopyOpen ||
    modals.locateChoices ||
    modals.shortcutsOpen ||
    Boolean(modals.printPreflightOpen) ||
    Boolean(modals.pdfAExportOpen) ||
    Boolean(modals.textRedactionOpen) ||
    Boolean(modals.commentExchangeOpen) ||
    Boolean(modals.signatureOpen)
  )
}

/**
 * Redo supports both Cmd/Ctrl+Shift+Z (macOS and cross-platform) and Ctrl+Y
 * (standard Windows desktop Redo).
 */
export function isRedoShortcut(event: KeyEventLike): boolean {
  if (event.altKey) return false
  const key = event.key.toLowerCase()
  if ((event.metaKey || event.ctrlKey) && event.shiftKey && key === 'z') return true
  if (event.ctrlKey && !event.metaKey && !event.shiftKey && key === 'y') return true
  return false
}

export function isUndoShortcut(event: KeyEventLike): boolean {
  if (event.altKey || event.shiftKey) return false
  return (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'z'
}

export function isPrintShortcut(event: KeyEventLike): boolean {
  if (event.altKey || event.shiftKey) return false
  return (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'p'
}

/** Open the keyboard shortcuts reference via Cmd/Ctrl+/ or plain `?`. */
export function isShortcutsHelpKey(event: KeyEventLike): boolean {
  if (event.altKey) return false
  if ((event.metaKey || event.ctrlKey) && !event.shiftKey && event.key === '/') return true
  if (!event.metaKey && !event.ctrlKey && event.key === '?') return true
  return false
}

export type PageNavigationTarget = 'first' | 'last' | 'prev' | 'next'

/**
 * Standard desktop PDF page navigation keys (PageUp/PageDown/Home/End) in
 * addition to arrow keys.
 */
export function resolvePageNavigationKey(event: KeyEventLike): PageNavigationTarget | null {
  if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return null
  if (event.key === 'PageDown') return 'next'
  if (event.key === 'PageUp') return 'prev'
  if (event.key === 'Home') return 'first'
  if (event.key === 'End') return 'last'
  return null
}

/**
 * Resolve which page IDs a thumbnail right-click context menu acts on:
 * if the right-clicked page is already part of the current selection, act on
 * the entire selection; otherwise act on the clicked page alone.
 */
export function thumbnailContextTargetIds(
  pageIds: readonly string[],
  selected: ReadonlySet<string>,
  clickedPageId: string
): string[] {
  if (!pageIds.includes(clickedPageId)) return []
  if (selected.has(clickedPageId) && selected.size > 1) {
    return pageIds.filter((id) => selected.has(id))
  }
  return [clickedPageId]
}

export interface ShortcutEntry {
  keys: string
  action: string
}

export interface ShortcutGroup {
  title: string
  items: ShortcutEntry[]
}

export function desktopShortcutGroups(isMac: boolean): ShortcutGroup[] {
  const mod = isMac ? '⌘' : 'Ctrl+'
  const shift = isMac ? '⇧' : 'Shift+'
  return [
    {
      title: 'File & Export',
      items: [
        { keys: `${mod}O`, action: 'Open a saved binder' },
        { keys: `${mod}I`, action: 'Add PDFs, spreadsheets, docs or images' },
        { keys: `${mod}S`, action: 'Save binder' },
        { keys: `${mod}${shift}S`, action: 'Save editable binder as…' },
        { keys: `${mod}E`, action: 'Save a copy to send out (preflight)' },
        { keys: `${mod}P`, action: 'Print binder' }
      ]
    },
    {
      title: 'Navigate & Search',
      items: [
        { keys: `${mod}F`, action: 'Find in binder' },
        { keys: `${mod}G / ${mod}${shift}G`, action: 'Next / previous Find match' },
        { keys: '↑ ↓ ← → / PgUp PgDn', action: 'Previous / next page' },
        { keys: 'Home / End', action: 'First / last page' },
        { keys: `${mod}B`, action: 'Add bookmark on current page' }
      ]
    },
    {
      title: 'Pages & History',
      items: [
        { keys: '[ / ]', action: 'Rotate selected page(s) 90° left / right' },
        { keys: `${mod}↑ / ${mod}↓`, action: 'Move selected page(s) up / down' },
        { keys: 'Backspace / Delete', action: 'Delete selected mark, shape or page(s)' },
        { keys: `${mod}Z`, action: 'Undo' },
        { keys: isMac ? `${mod}${shift}Z` : `Ctrl+Y / ${mod}${shift}Z`, action: 'Redo' }
      ]
    },
    {
      title: 'Review Marks, Shapes & Tools',
      items: [
        { keys: 'V / Esc', action: 'Select tool / clear selection' },
        { keys: 'T / X / F / C', action: 'Tick / Cross / Foot (F) / Calculator tape' },
        { keys: 'R / O / L / A / H / N', action: 'Rectangle / Ellipse / Line / Arrow / Highlight / Textbox' },
        { keys: '+ / -', action: 'Increase / decrease mark size' },
        { keys: `${mod}${shift}E / ${mod}${shift}U`, action: 'Edit a separate copy / Fill a form copy' },
        { keys: `${mod}${shift}A`, action: 'Go to an agent change waiting for approval' },
        { keys: `? / ${mod}/`, action: 'Open this keyboard shortcuts guide' }
      ]
    }
  ]
}

/**
 * Find the next menu item whose label starts with the typed character,
 * wrapping around from the currently focused item (WAI-ARIA menu type-ahead).
 */
export function findTypeaheadItem(labels: readonly string[], currentIndex: number, key: string): number | null {
  if (key.length !== 1 || !key.trim()) return null
  const needle = key.toLowerCase()
  const count = labels.length
  if (!count) return null
  for (let step = 1; step <= count; step++) {
    const idx = ((currentIndex < 0 ? -1 : currentIndex) + step) % count
    if (labels[idx].trim().toLowerCase().startsWith(needle)) return idx
  }
  return null
}
