/**
 * User-described headings and simple tables for the accessible send-out copy.
 *
 * The engine (`apply_accessible_tagging`, reached through `accessible_meta`) tags a
 * heading or table only when the person supplies it and the text really appears on
 * that page. Nothing here reads or guesses from a PDF. This module only turns what
 * a person typed into the engine's contract, or says clearly why it cannot.
 *
 * Engine contract (engine/workpaper_engine/accessible_export.py):
 *   headings: { pageIndex (zero-based output page), level 1..6, text }
 *   tables:   { pageIndex, caption?, headers[], rows[][] } with equal column counts
 *   the first heading in the document is level 1 and levels never skip downward.
 * A heading or table that is not found on its page makes the whole export refuse
 * before anything is written. Pages that already carry tags refuse new headings or
 * tables (binder.py UNSUPPORTED_SOURCE_STRUCTURE).
 *
 * Drafts are plain values owned by one preflight. Every draft is stamped with a key
 * for the page order and sources it was written against, and a different key at
 * export time makes it stale and blocks the export.
 */

export const STRUCTURE_LIMITS = {
  headings: 100,
  tables: 50,
  rows: 500,
  columns: 20,
  textLength: 500
} as const

export type AccessibleHeadingSpec = { pageIndex: number; level: number; text: string }
export type AccessibleTableSpec = {
  pageIndex: number
  caption?: string
  headers: string[]
  rows: string[][]
}
export type AccessibleStructureMeta = {
  headings?: AccessibleHeadingSpec[]
  tables?: AccessibleTableSpec[]
}
/** Everything the desktop may hand the engine as `accessible_meta`. */
export type AccessibleExportChoice = AccessibleStructureMeta & { title?: string; lang?: string }

export interface HeadingDraft { id: string; page: string; level: string; text: string }
export interface TableDraft { id: string; page: string; caption: string; paste: string }
export interface StructureDrafts {
  /** The context key these drafts were written against. */
  stamp: string
  seq: number
  headings: HeadingDraft[]
  tables: TableDraft[]
}

export interface StructureContext {
  /** Identity of the document, page order and sources the page numbers refer to. */
  key: string
  /** Binder pages, in the current order. */
  pageCount: number
  /** Pages the printable index would append after the binder pages (0 when none). */
  indexPageCount?: number
  /** Optional printed label for each binder page, used only to help a person check a page number. */
  pageLabels?: readonly string[]
}

export interface StructureIssue {
  /** The draft the issue belongs to, or null for one about the whole description. */
  id: string | null
  /** Plain name such as "Heading 2" or "Table 1". */
  label: string
  message: string
}

export type StructureResult =
  | { status: 'none' }
  | { status: 'ready'; meta: AccessibleStructureMeta; contextKey: string }
  | { status: 'invalid'; issues: StructureIssue[] }

/** What the preflight tells the app. Null means nothing to send. */
export type AccessibleStructureReport =
  | { ok: true; meta: AccessibleStructureMeta; contextKey: string }
  | { ok: false; issues: StructureIssue[] }
  | null

// ------------------------------------------------------------------ drafts

export function emptyStructureDrafts(stamp: string): StructureDrafts {
  return { stamp, seq: 1, headings: [], tables: [] }
}

export function addHeadingDraft(drafts: StructureDrafts): { drafts: StructureDrafts; id: string } {
  const id = `h${drafts.seq}`
  return {
    id,
    drafts: { ...drafts, seq: drafts.seq + 1, headings: [...drafts.headings, { id, page: '', level: '1', text: '' }] }
  }
}

export function addTableDraft(drafts: StructureDrafts): { drafts: StructureDrafts; id: string } {
  const id = `t${drafts.seq}`
  return {
    id,
    drafts: { ...drafts, seq: drafts.seq + 1, tables: [...drafts.tables, { id, page: '', caption: '', paste: '' }] }
  }
}

export function updateHeadingDraft(
  drafts: StructureDrafts, id: string, patch: Partial<Omit<HeadingDraft, 'id'>>
): StructureDrafts {
  return { ...drafts, headings: drafts.headings.map((entry) => (entry.id === id ? { ...entry, ...patch } : entry)) }
}

export function updateTableDraft(
  drafts: StructureDrafts, id: string, patch: Partial<Omit<TableDraft, 'id'>>
): StructureDrafts {
  return { ...drafts, tables: drafts.tables.map((entry) => (entry.id === id ? { ...entry, ...patch } : entry)) }
}

export function removeStructureDraft(drafts: StructureDrafts, id: string): StructureDrafts {
  return {
    ...drafts,
    headings: drafts.headings.filter((entry) => entry.id !== id),
    tables: drafts.tables.filter((entry) => entry.id !== id)
  }
}

/** The person has re-checked every page number against the current order. */
export function confirmStructureDrafts(drafts: StructureDrafts, key: string): StructureDrafts {
  return { ...drafts, stamp: key }
}

// ------------------------------------------------------------ context key

interface KeySession {
  pages: ReadonlyArray<{ id: string; source: string; index: number; rotate?: number; crop?: unknown }>
  sources: ReadonlyArray<{ id: string; path: string; fingerprint?: { sha256?: string } | null }>
}

/**
 * The page numbers a person types mean "this position in this order of these
 * sources". Anything that moves a page, swaps a source or changes its bytes
 * changes the key, which makes older drafts stale. The document id is part of it
 * so nothing can carry from one opened binder to another.
 */
export function structureContextFor(
  session: KeySession,
  documentId: string,
  labelOf?: (index: number) => string
): StructureContext {
  const used = new Set(session.pages.map((page) => page.source))
  const key = JSON.stringify([
    documentId,
    session.pages.map((page) => [page.id, page.source, page.index, page.rotate ?? 0, page.crop ?? null]),
    session.sources
      .filter((source) => used.has(source.id))
      .map((source) => [source.id, source.path, source.fingerprint?.sha256 ?? null])
  ])
  return {
    key,
    pageCount: session.pages.length,
    ...(labelOf ? { pageLabels: session.pages.map((_, index) => labelOf(index)) } : {})
  }
}

// ----------------------------------------------------------------- parsing

// Control characters other than tab (the cell separator) and line breaks, which split lines.
// Checked by code point so no unusual character has to appear in this source file.
function hasControl(text: string): boolean {
  for (let at = 0; at < text.length; at++) {
    const code = text.charCodeAt(at)
    if (code <= 0x08 || code === 0x0b || code === 0x0c || (code >= 0x0e && code <= 0x1f) ||
        (code >= 0x7f && code <= 0x9f) || code === 0x2028 || code === 0x2029) return true
  }
  return false
}

/** A whole one-based page number with no sign, spaces inside, leading zero or decimals. */
export function parsePageNumber(raw: string): number | null {
  const text = raw.trim()
  return /^[1-9][0-9]{0,6}$/.test(text) ? Number(text) : null
}

export type ParsedTable =
  | { ok: true; headers: string[]; rows: string[][] }
  | { ok: false; errors: string[] }

const MAX_REPORTED = 5

/**
 * First line is the column labels, each following line is one row, cells are
 * separated by tabs. Cells are kept exactly as typed: "(1,234.00)", "-5.00",
 * "$-12" and "=SUM(A1:A2)" stay text and nothing is calculated or reformatted.
 * A table that is not a clean rectangle is refused, never padded or trimmed.
 */
export function parseTablePaste(paste: string): ParsedTable {
  const lines = paste.split(/\r\n|\n|\r/)
  while (lines.length && lines[lines.length - 1].trim() === '') lines.pop()
  if (!lines.length) {
    return { ok: false, errors: ['Paste the table: column labels on the first line, then one line per row.'] }
  }
  const errors: string[] = []
  const report = (message: string): void => {
    if (errors.length < MAX_REPORTED) errors.push(message)
    else if (errors.length === MAX_REPORTED) errors.push('More problems follow. Fix these first.')
  }
  lines.forEach((line, at) => {
    if (hasControl(line)) report(`Line ${at + 1} has a control character. Paste plain text only.`)
  })
  const headers = lines[0].split('\t')
  if (headers.length > STRUCTURE_LIMITS.columns) {
    report(`Tables are limited to ${STRUCTURE_LIMITS.columns} columns; line 1 has ${headers.length}.`)
  }
  headers.forEach((label, at) => {
    if (label.trim() === '') report(`Column label ${at + 1} on line 1 is empty. Every column needs a label.`)
  })
  if (lines.length < 2) report('Add at least one data line under the column labels.')
  if (lines.length - 1 > STRUCTURE_LIMITS.rows) {
    report(`Tables are limited to ${STRUCTURE_LIMITS.rows} data lines; this has ${lines.length - 1}.`)
  }
  const rows: string[][] = []
  lines.slice(1).forEach((line, offset) => {
    const number = offset + 2
    const cells = line.split('\t')
    if (line.trim() === '') {
      report(`Line ${number} is blank. Remove it or fill it in.`)
    } else if (cells.length !== headers.length) {
      report(`Line ${number} has ${cells.length} column${cells.length === 1 ? '' : 's'}, ` +
        `but there are ${headers.length} column label${headers.length === 1 ? '' : 's'}.`)
    } else {
      rows.push(cells)
    }
  })
  return errors.length ? { ok: false, errors } : { ok: true, headers, rows }
}

// -------------------------------------------------------------- validation

const blankHeading = (draft: HeadingDraft): boolean => draft.page.trim() === '' && draft.text.trim() === ''
const blankTable = (draft: TableDraft): boolean =>
  draft.page.trim() === '' && draft.caption.trim() === '' && draft.paste.trim() === ''

function pageProblem(raw: string, context: StructureContext): { page: number } | { error: string } {
  const page = parsePageNumber(raw)
  if (page === null) {
    return { error: raw.trim() === ''
      ? 'Enter the page number, counting from 1.'
      : 'The page must be a whole number starting at 1.' }
  }
  if (page <= context.pageCount) return { page }
  const index = context.indexPageCount ?? 0
  if (index > 0 && page <= context.pageCount + index) {
    return { error: `Page ${page} is a printable index page. Only binder pages 1 to ${context.pageCount} can be described.` }
  }
  return { error: `Page ${page} is past the end of the binder (${context.pageCount} page${context.pageCount === 1 ? '' : 's'}).` }
}

function singleLineProblem(text: string, what: string): string | null {
  if (/[\r\n]/.test(text)) return `${what} must be a single line.`
  if (hasControl(text) || text.includes('\t')) return `${what} has a control or tab character. Use plain text.`
  if (text.length > STRUCTURE_LIMITS.textLength) {
    return `${what} is longer than ${STRUCTURE_LIMITS.textLength} characters.`
  }
  return null
}

/**
 * Checks that can be decided without the page text. The first heading of the
 * document must be level 1 and a level can only appear once the level above it
 * has. Their order inside one page is the engine's (top to bottom on the page),
 * so only conditions that no ordering can satisfy are refused here. The engine
 * still decides everything that needs the page content.
 */
function hierarchyIssues(headings: ReadonlyArray<{ pageIndex: number; level: number }>): string[] {
  if (!headings.length) return []
  const messages: string[] = []
  const firstPage = Math.min(...headings.map((heading) => heading.pageIndex))
  if (!headings.some((heading) => heading.pageIndex === firstPage && heading.level === 1)) {
    messages.push(`The first heading in the binder (page ${firstPage + 1}) must be level 1.`)
  }
  const levels = new Set(headings.map((heading) => heading.level))
  const top = Math.max(...levels)
  for (let level = 2; level <= top; level++) {
    if (levels.has(level) && !levels.has(level - 1)) {
      messages.push(`Heading levels cannot skip: level ${level} is used but level ${level - 1} is not.`)
      break
    }
  }
  return messages
}

/**
 * Turn the drafts into engine metadata, or say exactly what is wrong.
 *
 * Blank entries are ignored. Anything partly filled, stale, out of range or
 * malformed is an issue, and one issue makes the whole result invalid so a
 * half-described binder is never exported.
 */
export function buildAccessibleStructure(drafts: StructureDrafts, context: StructureContext): StructureResult {
  const issues: StructureIssue[] = []
  const headings: AccessibleHeadingSpec[] = []
  const tables: AccessibleTableSpec[] = []
  const active = drafts.headings.filter((draft) => !blankHeading(draft)).length +
    drafts.tables.filter((draft) => !blankTable(draft)).length
  if (active === 0) return { status: 'none' }

  if (drafts.stamp !== context.key) {
    issues.push({
      id: null,
      label: 'Headings and tables',
      message: 'The page order or sources changed after these entries were written. ' +
        'Check each page number against the current order, then confirm them.'
    })
  }
  if (drafts.headings.length > STRUCTURE_LIMITS.headings) {
    issues.push({ id: null, label: 'Headings', message: `Describe at most ${STRUCTURE_LIMITS.headings} headings.` })
  }
  if (drafts.tables.length > STRUCTURE_LIMITS.tables) {
    issues.push({ id: null, label: 'Tables', message: `Describe at most ${STRUCTURE_LIMITS.tables} tables.` })
  }

  drafts.headings.forEach((draft, at) => {
    if (blankHeading(draft)) return
    const label = `Heading ${at + 1}`
    const fail = (message: string): void => { issues.push({ id: draft.id, label, message }) }
    const page = pageProblem(draft.page, context)
    if ('error' in page) fail(page.error)
    const level = /^[1-6]$/.test(draft.level) ? Number(draft.level) : null
    if (level === null) fail('Choose a heading level from 1 to 6.')
    const text = draft.text.trim()
    const textProblem = text ? singleLineProblem(text, 'The heading text') : 'Enter the heading text exactly as it is printed on the page.'
    if (textProblem) fail(textProblem)
    if (!('error' in page) && level !== null && !textProblem) {
      headings.push({ pageIndex: page.page - 1, level, text })
    }
  })

  drafts.tables.forEach((draft, at) => {
    if (blankTable(draft)) return
    const label = `Table ${at + 1}`
    const fail = (message: string): void => { issues.push({ id: draft.id, label, message }) }
    const page = pageProblem(draft.page, context)
    if ('error' in page) fail(page.error)
    const caption = draft.caption.trim()
    const captionProblem = caption ? singleLineProblem(caption, 'The caption') : null
    if (captionProblem) fail(captionProblem)
    const parsed = parseTablePaste(draft.paste)
    if (!parsed.ok) parsed.errors.forEach(fail)
    if (!('error' in page) && parsed.ok && !captionProblem) {
      tables.push({
        pageIndex: page.page - 1,
        ...(caption ? { caption } : {}),
        headers: parsed.headers,
        rows: parsed.rows
      })
    }
  })

  const hierarchy = hierarchyIssues(headings)
  // Only report the hierarchy once every heading is otherwise valid, so one
  // typo is not buried under follow-on messages about levels.
  if (!issues.some((issue) => issue.label.startsWith('Heading ') || issue.id === null)) {
    hierarchy.forEach((message) => issues.push({ id: null, label: 'Heading levels', message }))
  }

  if (issues.length) return { status: 'invalid', issues }
  return {
    status: 'ready',
    contextKey: context.key,
    meta: {
      ...(headings.length ? { headings } : {}),
      ...(tables.length ? { tables } : {})
    }
  }
}

export function structureReport(result: StructureResult): AccessibleStructureReport {
  if (result.status === 'ready') return { ok: true, meta: result.meta, contextKey: result.contextKey }
  if (result.status === 'invalid') return { ok: false, issues: result.issues }
  return null
}

/**
 * The export choice the app sends: title and language as before, plus the
 * described structure when it is ready. A refusal is returned as text so the
 * caller can stop; it is never turned into a partial choice.
 */
export function accessibleChoiceWithStructure(
  base: { title?: string; lang?: string },
  report: AccessibleStructureReport,
  currentKey: string
): { ok: true; choice: AccessibleExportChoice } | { ok: false; message: string } {
  if (!report) return { ok: true, choice: base }
  if (!report.ok) {
    return { ok: false, message: 'Headings and tables need attention before the copy can be created. Open Send-out readiness and fix them.' }
  }
  if (report.contextKey !== currentKey) {
    return { ok: false, message: 'The binder changed after the headings and tables were described. Review them again before sending.' }
  }
  return { ok: true, choice: { ...base, ...report.meta } }
}

export const STRUCTURE_HELP: readonly string[] = [
  'Optional. Describe headings and simple tables exactly as they are printed. Nothing is guessed from the PDF.',
  'Page is the binder page, counting from 1. If the text is not found on that page, the copy is refused and nothing is written.',
  'For a table, paste tab-separated rows from a spreadsheet. The first line is the column labels. Values stay as typed, including (1,234.00) and -5.00, and formulas are never calculated.',
  'The first heading must be level 1 and levels cannot skip. A caption must be its own printed line next to the table.',
  'Pages that already have tags cannot take new headings or tables.'
]
