/**
 * Desktop binder review row, headless. Synthetic source inspection only.
 *
 * Guards the structure that the hidden Electron checks measure: the row holds
 * Find, Edit PDF, PDF tools and Review binder; every other command (nine,
 * including Create a fillable PDF) is an item inside PDF tools; the count lives inside the Review binder button and is
 * described for zero, one and many; the long status line is gone; and no
 * narrow-window rule hides the row's controls on a fine pointer.
 *
 *   npm run verify:binder-toolbar
 */
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { reviewCountDescription } from '../src/renderer/src/review-count'

const results: Array<[string, boolean]> = []
const check = (name: string, ok: boolean): void => {
  results.push([name, ok])
}

const root = path.resolve(__dirname, '..', 'src', 'renderer', 'src')
const app = readFileSync(path.join(root, 'App.tsx'), 'utf8')
const css = readFileSync(path.join(root, 'styles.css'), 'utf8')
const menu = readFileSync(path.join(root, 'components', 'PdfToolsMenu.tsx'), 'utf8')

const barStart = app.indexOf('<div className="binder-review-bar">')
const barEnd = app.indexOf('</div>', app.indexOf('review-binder-group', barStart))
const bar = barStart >= 0 ? app.slice(barStart, barEnd) : ''

// ---- the row's direct controls
check('the row renders Find and Edit PDF as direct buttons',
  /<button className="binder-find-trigger"[^>]*onClick=\{openFind\}/.test(bar) &&
  /className="native-editor-trigger" onClick=\{openNativeEditor\}/.test(bar))
check('the row renders PDF tools and the Review binder group',
  bar.includes('<PdfToolsMenu') && bar.includes('className="review-binder-group"'))
const direct = bar.replace(/<PdfToolsMenu[\s\S]*?\n          \/>/, '')
check('no other PDF command is a direct button in the row',
  !/compare-trigger|pdf-accessibility-trigger|document-properties-trigger|form-copy-trigger|form-author-trigger|crop-pages-trigger|extract-pages-trigger|searchable-copy-trigger|redaction-copy-trigger|locate-original-trigger/.test(direct))

// ---- every moved command keeps its class and action inside PDF tools
const moved: Array<[string, string]> = [
  ['pdf-ocr-batch-trigger', '() => void recognizeDocument()'], ['edit-copy-trigger', 'openEditCopy'],
  ['compare-trigger', 'openCompare'], ['pdf-accessibility-trigger', 'openAccessibility'],
  ['doc-intel-trigger', 'openDocIntel'],
  ['document-properties-trigger', 'openDocumentProperties'], ['form-copy-trigger', 'openFormCopy'],
  ['form-author-trigger', 'openFormAuthor'],
  ['crop-pages-trigger', '() => openCrop()'], ['extract-pages-trigger', "() => openExtract('extract')"], ['searchable-copy-trigger', "() => openExtract('searchable')"],
  ['redaction-copy-trigger', "() => openExtract('redact')"], ['locate-original-trigger', 'startLocateOriginal']
]
const tools = bar.slice(bar.indexOf('<PdfToolsMenu'))
for (const [cls, action] of moved) {
  const at = tools.indexOf(`className: '${cls}'`)
  const end = tools.indexOf('}', tools.indexOf('onSelect', at))
  check(`PDF tools item ${cls} runs ${action}`, at >= 0 && tools.slice(at, end + 1).includes(`onSelect: ${action}`))
}
check('Fill a form keeps its visible and announced shortcut',
  tools.includes("keyShortcuts: 'Control+Shift+U Meta+Shift+U'") && menu.includes('aria-keyshortcuts={item.keyShortcuts}') &&
  tools.includes('shortcut: `${MOD}${SHIFT}U`'))
check('the keyboard shortcuts still call the same handlers',
  /shortcut && e\.shiftKey && e\.key\.toLowerCase\(\) === 'u'[\s\S]{0,200}openFormCopy\(\)/.test(app) &&
  /shortcut && e\.shiftKey && e\.key\.toLowerCase\(\) === 'e'[\s\S]{0,200}openEditCopy\(\)/.test(app) &&
  /shortcut && e\.key\.toLowerCase\(\) === 'f'[\s\S]{0,600}openFind\(\)/.test(app))

const expectedItems = [
  ['pdf-ocr-batch-trigger', 'Recognize text in scans (OCR)'],
  ['edit-copy-trigger', 'Edit a separate copy…'],
  ['compare-trigger', 'Compare pages…'],
  ['pdf-accessibility-trigger', 'Inspect PDF…'],
  ['doc-intel-trigger', 'Document Intelligence…'],
  ['document-properties-trigger', 'PDF title/language…'],
  ['form-copy-trigger', 'Fill a form…'],
  ['form-author-trigger', 'Create a fillable PDF…'],
  ['pdf-sanitize-trigger', 'Save a safe copy…'],
  ['pdf-compress-trigger', 'Save a smaller copy…'],
  ['pdf-pages-trigger', 'Export pages as images…'],
  ['paste-page-trigger', 'Paste as a new page'],
  ['print-binder-trigger', 'Print…'],
  ['stamp-copy-trigger', 'Header, footer and watermark…'],
  ['table-export-trigger', 'Table to Excel…'],
  ['crop-pages-trigger', 'Crop page…'],
  ['extract-pages-trigger', 'Extract pages…'],
  ['searchable-copy-trigger', 'OCR one page in a copy…'],
  ['redaction-copy-trigger', 'Redact a copy…'],
  ['locate-original-trigger', 'Locate original…'],
  ['pdfa-export-trigger', 'Export PDF/A-2b…'],
  ['text-redaction-trigger', 'Vector text redaction…'],
  ['comment-exchange-trigger', 'Comments & XFDF…'],
  ['pdf-signatures-trigger', 'Digital signatures…'],
  ['split-pdf-trigger', 'Split PDF…']
]
const selectors = [...tools.matchAll(/className: '([^']+)'/g)].map((m) => m[1])
const labels = [...tools.matchAll(/label: '([^']+)'/g)].map((m) => m[1])
check('PDF tools lists all 25 commands in order with their unique selectors',
  selectors.length === expectedItems.length && labels.length === expectedItems.length &&
  expectedItems.every(([selector, label], index) => selectors[index] === selector && labels[index] === label))
check('PDF tools has Create a fillable PDF immediately after Fill a form',
  labels.indexOf('Fill a form…') >= 0 &&
  labels.indexOf('Create a fillable PDF…') === labels.indexOf('Fill a form…') + 1)
check('NativeEditorWorkspace is mounted once', (app.match(/<NativeEditorWorkspace\b/g) ?? []).length === 1)
const deliveryItems: Array<[string, string]> = [
  ['pdfa-export-trigger', 'Export PDF/A-2b…'],
  ['text-redaction-trigger', 'Vector text redaction…'],
  ['comment-exchange-trigger', 'Comments & XFDF…'],
  ['pdf-signatures-trigger', 'Digital signatures…'],
  ['split-pdf-trigger', 'Split PDF…']
]
for (const [cls, lbl] of deliveryItems) {
  check(`PDF tools includes delivery-prep item ${cls}`, tools.includes(`className: '${cls}'`) && tools.includes(`label: '${lbl}'`))
}
for (const ws of ['PrintPreflightWorkspace', 'PdfAExportWorkspace', 'TextRedactionWorkspace', 'CommentExchangeWorkspace', 'SignatureWorkspace', 'SplitPdfWorkspace']) {
  check(`${ws} is mounted once`, (app.match(new RegExp(`<${ws}\\b`, 'g')) ?? []).length === 1)
}
const author = labels.indexOf('Create a fillable PDF…')
check('safe copy, smaller copy, page images and paste follow Create a fillable PDF in that order',
  labels[author + 1] === 'Save a safe copy…' && labels[author + 2] === 'Save a smaller copy…' &&
  labels[author + 3] === 'Export pages as images…' &&
  labels[author + 4] === 'Paste as a new page' && labels[author + 5] === 'Print…' &&
  labels[author + 6] === 'Header, footer and watermark…' && labels[author + 7] === 'Table to Excel…')
check('Create a fillable PDF has no shortcut of its own and the touch and empty-window entries stay distinct',
  !/form-author-trigger[\s\S]{0,300}?shortcut/.test(tools.slice(tools.indexOf("className: 'form-author-trigger'"), tools.indexOf("className: 'extract-pages-trigger'"))) &&
  app.includes('className="touch-form-author-menu"') && app.includes('className="link form-author-empty-trigger"'))
check('the form author workspace is mounted once',
  (app.match(/<FormAuthorWorkspace\b/g) ?? []).length === 1)

// ---- touch-only entries never show on the desktop, and do show on a touch screen
const touchMenus = [...new Set([...app.matchAll(/className="(touch-[a-z-]+-menu)"/g)].map((m) => m[1]))]
check('every touch-only toolbar entry is hidden on the desktop and shown on a touch screen',
  touchMenus.length >= 11 && touchMenus.every((name) =>
    [...css.matchAll(/^(\.touch-[^{]*)\{ display: none; \}/gm)].some((m) => m[1].split(/[\s,]+/).includes(`.${name}`)) &&
    css.includes(`.app:has(.touch-review-nav) .toolbar .${name}`)))

// ---- the count
check('the badge shows the existing openReviewCount and nothing else',
  app.includes('const openReviewCount = review.active.length + review.handoffPending.length + review.footingExceptions.length') &&
  /className="review-binder-count" aria-hidden="true">\{openReviewCount\}</.test(bar))
check('the count is inside the Review binder button, which is inside one nowrap group',
  /<span className="review-binder-group">\s*<button[\s\S]*?Review binder[\s\S]*?review-binder-count[\s\S]*?<\/button>/.test(bar) &&
  /\.review-binder-group \{[^}]*flex-flow: row nowrap;[^}]*white-space: nowrap;/.test(css))
check('the button is described by the count description, not renamed by it',
  bar.includes('aria-describedby="review-binder-count-description"') &&
  bar.includes('id="review-binder-count-description"') && !/aria-label=/.test(bar.slice(bar.indexOf('review-binder-group'))))
check('zero, one and many are described',
  reviewCountDescription(0).startsWith('No open review items') &&
  reviewCountDescription(1).startsWith('1 open review item.') && !reviewCountDescription(1).includes('items') &&
  reviewCountDescription(2).startsWith('2 open review items.') && reviewCountDescription(11).startsWith('11 open review items.'))
check('bad counts read as none', reviewCountDescription(-3).startsWith('No open') && reviewCountDescription(Number.NaN).startsWith('No open'))
check('the long status summary is gone from the row',
  !/without review status|need(?:s)? attention|footing exception\(s\) decided|No flagged findings/.test(bar))

// ---- styles
check('the row wraps and no longer scrolls sideways or hides its status text',
  /\.binder-review-bar \{[^}]*flex-wrap: wrap;/.test(css) && !/\.binder-review-bar \{[^}]*overflow-x/.test(css) &&
  !/\.binder-review-bar > span/.test(css))
check('no rule hides the row buttons for a narrow window',
  !/\.binder-review-bar button \{ display: none; \}/.test(css) && !/touch-review-nav\) \.binder-review-bar button/.test(css))
const coarse = css.match(/@media \(pointer: coarse\) \{\s*\.app:has\(\.touch-review-nav\) \.binder-review-bar \{ display: none; \}\s*\}/)
check('only a coarse pointer hides the row, because the touch navigation and Tools sheet replace it', !!coarse)
check('touch entry paths are still rendered',
  app.includes('className="touch-find-trigger"') && app.includes('className="touch-edit-copy-trigger"') &&
  app.includes('className="touch-native-editor-trigger"') &&
  app.includes('className="touch-recognize-menu"') &&
  app.includes('className="touch-locate-original-menu"') && app.includes('className="touch-compare-menu"'))

// ---- menu behaviour
check('the menu is a fixed, viewport-clamped panel that scrolls inside itself',
  /\.pdf-tools-menu \{[^}]*position: fixed;[^}]*overflow-y: auto;/.test(css) &&
  menu.includes('visualViewport') && menu.includes('Math.min(rect.left, viewW - width - EDGE)') && menu.includes('useAbove'))
check('the menu supports arrows, Home, End, Escape and Tab, and returns focus before acting',
  ['ArrowDown', 'ArrowUp', 'Home', 'End', 'Escape', 'Tab'].every((key) => menu.includes(`'${key}'`)) &&
  /close\(true\)\s*item\.onSelect\(\)/.test(menu) && menu.includes('role="menu"') && menu.includes('role="menuitem"') &&
  menu.includes('aria-haspopup="menu"') && menu.includes('aria-expanded={open}'))
check('the unrelated top markup toolbar is untouched',
  app.includes('className="toolbar-row"') && /\.toolbar-row \{\s*display: flex;\s*align-items: center;\s*flex-wrap: wrap;/.test(css))

let failed = 0
for (const [name, ok] of results) {
  if (!ok) failed += 1
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}`)
}
if (failed) {
  console.error(`${failed} binder toolbar check(s) failed`)
  process.exit(1)
}
console.log(`PASS binder toolbar: ${results.length} checks`)
