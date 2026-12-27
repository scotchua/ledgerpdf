/**
 * Milestones 31 & 52 (DI-006): Genuine Native Calculator Tape & Review Bridge
 * directly against LedgerPDF's authoritative `session.ts` state model.
 *
 * Bridges Document Intelligence extracted table columns & financial figures
 * directly into LedgerPDF's native `Session`, `addTape`, `compareTapeToStated`,
 * `pushTapeEntry`, `updateTapeEntry`, `removeTapeEntry`, `setPageStatus`, and
 * `TapeSource`, preserving stable page IDs, source SHA-256 fingerprints,
 * exact evidence rectangles, existing follow-up notes, reviewer decisions,
 * undo stack history, and ALL unresolved footing exceptions (including the
 * mandatory $250 unresolved discrepancy invariant).
 *
 * Source links are never inferred from the active page. A tape line or stated
 * total links to a printed figure only when every one of these holds:
 *
 *  - the cell's sourceRef names a lowercase SHA-256 and a 0-based page index
 *    that equal `tapeSourceIdentity` for a binder page (so reopened binders are
 *    checked against their recorded evidence origin, never the cell's claim);
 *  - the bytes that binder page actually displays are those same bytes (same
 *    PDF source fingerprint and page index). The engine IR box is normalized on
 *    that file's displayed CropBox with its own /Rotate applied (origin top
 *    left, see engine ir.BBox and analyzer coordinate_transform). TapeSource
 *    rects are in the binder's visual frame, which adds the page's user
 *    rotation delta and crop (see printed-figures.ts and page-crop.ts). When the DI file
 *    is not the displayed file (for example the original input behind a
 *    reopened binder page, whose baked-in rotation is no longer recorded) the
 *    frame cannot be verified, so no link is made;
 *  - the box is a valid normalized rectangle (no clamping or repair);
 *  - the provenance is native extraction (OCR and inferred boxes are estimates);
 *  - the cell text is itself one printed figure whose signed cents equal the
 *    tape amount, as `printedFigureCents` (the picker grammar) reads it;
 *  - exactly one binder page qualifies, or the active page is one of several
 *    qualifying duplicates.
 *
 * Anything else keeps the figure as a manual line with no source, and every
 * existing line, link and footing exception is left exactly as it was.
 */

import { sourceRectToPage } from '../../../../shared/page-crop'
import {
  addTape,
  compareTapeToStated,
  printedFigureCents,
  pushTapeEntry,
  removeTapeEntry,
  tapeFitError,
  TAPE_FIT_ERROR,
  samePrintedOccurrence,
  setPageStatus,
  tapeSourceIdentity,
  updateTapeEntry,
  type BinderPage,
  type Session,
  type TapeEntry,
  type TapeSource
} from '../../session'

export interface NativeSourceEvidence {
  sourceId: string
  page: number // 0-based physical page index
  rect: [number, number, number, number] // Normalized [x0, y0, x1, y1]
  fileSha256?: string
  provenance?: string
}

export interface NativeTapeEntry {
  value: number // positive magnitude in whole-cent precision
  op: '+' | '-'
  caption?: string
  evidence?: NativeSourceEvidence
  manualAdjustment?: boolean
}

export interface NativeFootingComparison {
  statedTotalCents: number
  computedTotalCents: number
  varianceCents: number
  status: 'matched' | 'open' | 'resolved' | 'waived'
  reviewerNote?: string
  evidence?: NativeSourceEvidence
}

export interface NativeTape {
  id: string
  title: string
  page: number
  entries: NativeTapeEntry[]
  footing?: NativeFootingComparison
  createdBy: 'human' | 'agent-proposed'
}

export interface NativePageReviewState {
  page: number
  status: 'unreviewed' | 'reviewed'
  reviewedBy?: string
}

export interface NativeWorkpaperState {
  revision: number
  tapes: NativeTape[]
  pageReviews: Record<number, NativePageReviewState>
  reviewHistory: Array<{ timestampUtc: string; actor: string; action: string; tapeId?: string; detail: string }>
}

// ------------------------------------------------------------ exact amounts

/**
 * One amount magnitude: conventional US grouping (every group after the first
 * is exactly three digits, and a grouped figure never starts with 0) or a plain
 * digit run, with at most two decimals. Whitespace is never allowed inside it.
 */
const AMOUNT = String.raw`((?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]{1,2})?|\.[0-9]{1,2})`
const CURRENCY = '[$£€]'

/**
 * Every accepted layout, each with exactly one sign carrier. A figure with two
 * sign carriers ("(-100.00)", "-100.00-") or an unrecognised suffix ("CR",
 * "DR") matches none of them and is refused rather than guessed.
 */
const AMOUNT_LAYOUTS: ReadonlyArray<{ pattern: RegExp; negative: boolean }> = [
  // (1,234.56)  ($1,234.56)  ( $ 1,234.56 )
  { pattern: new RegExp(String.raw`^\(\s*(?:${CURRENCY}\s*)?${AMOUNT}\s*\)$`), negative: true },
  // $(1,234.56)
  { pattern: new RegExp(String.raw`^${CURRENCY}\s*\(\s*${AMOUNT}\s*\)$`), negative: true },
  // -1,234.56  -$1,234.56  - $ 1,234.56
  { pattern: new RegExp(String.raw`^-\s*(?:${CURRENCY}\s*)?${AMOUNT}$`), negative: true },
  // $-1,234.56
  { pattern: new RegExp(String.raw`^${CURRENCY}\s*-\s*${AMOUNT}$`), negative: true },
  // 1,234.56-  $1,234.56 -
  { pattern: new RegExp(String.raw`^(?:${CURRENCY}\s*)?${AMOUNT}\s*-$`), negative: true },
  // 1,234.56  $1,234.56  $ 1,234.56
  { pattern: new RegExp(String.raw`^(?:${CURRENCY}\s*)?${AMOUNT}$`), negative: false }
]

/**
 * Read one extracted financial figure as exact signed whole cents, or null.
 *
 * Accepted: conventional US grouping ("1,234,567.89"), accounting parentheses,
 * a leading or trailing minus (ASCII, Unicode minus U+2212, en dash, small or
 * full-width hyphen-minus), a leading $ / pound / euro sign (including the
 * full-width and small dollar signs), and Unicode spacing around sign and
 * currency.
 *
 * Refused (null): malformed grouping ("1,2.00", "12,34.00", "0,123"), spaces
 * inside digits ("1 2.00"), conflicting or doubled signs ("(-1.00)",
 * "-1.00-"), CR/DR suffixes (their sign depends on the schedule), more than two
 * decimals (cent loss), values beyond the safe integer cent range, and any
 * amount whose cents do not replay exactly through the native tape's decimal
 * `value` (session.ts stores dollars and re-reads Math.round(value * 100)).
 */
export function parseExactCents(raw: string): number | null {
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim()
  // A long token is not one printed figure; this also bounds the regex work.
  if (!trimmed || trimmed.length > 64) return null
  // Dash-only cells are nil placeholders, not zero.
  if (/^[‐-―−﹘﹣－\s-]+$/.test(trimmed)) return null
  const text = trimmed
    .replace(/[−–﹣－]/g, '-')
    .replace(/[＄﹩]/g, '$')

  let negative = false
  let magnitude: string | undefined
  for (const layout of AMOUNT_LAYOUTS) {
    const match = layout.pattern.exec(text)
    if (match) {
      negative = layout.negative
      magnitude = match[1]
      break
    }
  }
  if (magnitude === undefined) return null

  const [wholeRaw, frac = ''] = magnitude.split('.')
  const whole = wholeRaw.replace(/,/g, '').replace(/^0+/, '')
  // 17 whole digits already exceed the safe cent range; avoid giant BigInts.
  if (whole.length > 16) return null
  const exact = BigInt(whole || '0') * 100n + BigInt(frac.padEnd(2, '0'))
  if (exact > BigInt(Number.MAX_SAFE_INTEGER)) return null
  const cents = Number(exact)
  if (!centsToNativeTapeLine(cents)) return null
  return negative && cents !== 0 ? -cents : cents
}

/** Whole cents to a native tape line, refusing anything that would not replay exactly. */
export function centsToNativeTapeLine(cents: number): { value: number; op: '+' | '-' } | null {
  if (!Number.isSafeInteger(cents)) return null
  const magnitude = Math.abs(cents)
  const value = magnitude / 100
  if (Math.round(value * 100) !== magnitude) return null
  return { value, op: cents < 0 ? '-' : '+' }
}

/** Exact decimal text of whole cents, read back identically by session.ts parseMoney. */
function centsText(cents: number): string {
  const digits = String(Math.abs(cents)).padStart(3, '0')
  return `${cents < 0 ? '-' : ''}${digits.slice(0, -2)}.${digits.slice(-2)}`
}

export function computeTapeCents(entries: readonly NativeTapeEntry[]): number {
  let total = 0
  for (const e of entries) {
    const mag = Math.round(e.value * 100)
    total += e.op === '-' ? -mag : mag
  }
  return total
}

export interface ExtractedCellInput {
  row: number
  col: number
  text: string
  isHeader?: boolean
  rowRole?: string
  /** Extracted span; a cell spanning several grid positions has no single printed origin. */
  rowSpan?: number
  colSpan?: number
  sourceRef?: {
    fileSha256?: string
    pageIndex: number
    box: [number, number, number, number]
    provenance?: string
  } | null
}

// --------------------------------------------------------- source evidence

type Rect = [number, number, number, number]

const SHA256 = /^[a-f0-9]{64}$/

function isNormalizedRect(box: unknown): box is Rect {
  return Array.isArray(box) && box.length === 4 &&
    box.every((n) => typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= 1) &&
    box[0] < box[2] && box[1] < box[3]
}

/**
 * Engine IR box (displayed CropBox frame of the analyzed file) to the binder's
 * visual frame, applying the page's user rotation delta exactly as
 * printed-figures.ts does for native Find and picker figures.
 */
function binderVisualRect(box: Rect, page: Session['pages'][number]): Rect | null {
  const { rotate } = page as { rotate: unknown }
  if (typeof rotate !== 'number' || !Number.isInteger(rotate) || rotate % 90 !== 0) return null
  // A cell in the hidden part of a cropped page falls outside 0 to 1 and is not linked.
  const rect: Rect = sourceRectToPage(box, page)
  return isNormalizedRect(rect) ? rect : null
}

export type CellSourceResolution =
  | { status: 'linked'; source: TapeSource }
  | {
      status: 'manual'
      reason:
        | 'no-source-ref'
        | 'not-native-text'
        | 'invalid-digest'
        | 'invalid-page-index'
        | 'invalid-rect'
        | 'not-a-printed-figure'
        | 'no-verified-page'
        | 'ambiguous-page'
    }

/**
 * Decide whether one extracted cell can carry a native TapeSource, and to which
 * binder page. `cents` is the signed amount the tape will record for the cell.
 */
export function resolveCellTapeSource(
  session: Session,
  activePageId: string | null | undefined,
  cell: ExtractedCellInput,
  cents: number
): CellSourceResolution {
  const ref = cell.sourceRef
  if (!ref) return { status: 'manual', reason: 'no-source-ref' }
  if (ref.provenance !== undefined && ref.provenance !== 'extracted') {
    return { status: 'manual', reason: 'not-native-text' }
  }
  const sha = ref.fileSha256
  if (typeof sha !== 'string' || !SHA256.test(sha)) return { status: 'manual', reason: 'invalid-digest' }
  const pageIndex = ref.pageIndex
  if (typeof pageIndex !== 'number' || !Number.isSafeInteger(pageIndex) || pageIndex < 0) {
    return { status: 'manual', reason: 'invalid-page-index' }
  }
  if (!isNormalizedRect(ref.box)) return { status: 'manual', reason: 'invalid-rect' }
  const box: Rect = [ref.box[0], ref.box[1], ref.box[2], ref.box[3]]

  // The stored text must itself be the printed figure, with these exact cents.
  const text = typeof cell.text === 'string' ? cell.text.trim() : ''
  const printed = text ? printedFigureCents(text) : null
  if (printed === null || Object.is(printed, -0) || printed !== cents) {
    return { status: 'manual', reason: 'not-a-printed-figure' }
  }

  const candidates: Array<{ page: BinderPage; rect: Rect }> = []
  for (const page of session.pages) {
    const identity = tapeSourceIdentity(session, page)
    if (!identity.fingerprint || identity.fingerprint !== sha || identity.sourceIndex !== pageIndex) continue
    // The analyzed bytes must be the bytes this binder page displays, or the
    // IR frame cannot be tied to the page's visual frame.
    const file = session.sources.find((source) => source.id === page.source)
    if (!file || file.kind !== 'pdf' || file.fingerprint?.sha256 !== sha || page.index !== pageIndex) continue
    const rect = binderVisualRect(box, page)
    if (rect) candidates.push({ page, rect })
  }
  const chosen = candidates.find((candidate) => candidate.page.id === activePageId) ??
    (candidates.length === 1 ? candidates[0] : undefined)
  if (!chosen) {
    return { status: 'manual', reason: candidates.length > 1 ? 'ambiguous-page' : 'no-verified-page' }
  }
  const identity = tapeSourceIdentity(session, chosen.page)
  return {
    status: 'linked',
    source: {
      page: chosen.page.id,
      rect: chosen.rect,
      text,
      sourceIndex: identity.sourceIndex,
      fingerprint: identity.fingerprint as string
    }
  }
}

function sameOccurrence(a: TapeSource | undefined, b: TapeSource, pages: Session['pages']): boolean {
  if (!a) return false
  return (a.page === b.page && a.rect.every((edge, i) => edge === b.rect[i])) || samePrintedOccurrence(a, b, pages)
}

// ------------------------------------------------------------ native tapes

export interface SessionTapeApplyResult {
  session: Session
  tapeId: string
  addedEntries: number
  /** Lines that carry a verified printed-source link. The rest are manual. */
  linkedEntries: number
  statedTotalRaw: string | null
  /** True only when the stated total was recorded with a verified printed source. */
  statedSourceLinked: boolean
  footingError?: string
}

/**
 * Create a genuine native LedgerPDF Session tape directly via `session.ts`'s
 * `addTape` + `compareTapeToStated` from selected extracted table columns.
 * Preserves ALL existing session pages, fingerprints, follow-up notes,
 * reviewer decisions, and open footing exceptions untouched.
 */
export function createSessionTapeFromTableColumns(
  session: Session,
  params: {
    pageId: string
    title: string
    cells: readonly ExtractedCellInput[]
    selectedCols: number[]
    labelCol?: number
    nx?: number
    ny?: number
    author?: string
  }
): SessionTapeApplyResult {
  if (!session.pages.some((page) => page.id === params.pageId)) {
    throw new Error('The binder page for this tape was not found. Open a binder page and try again.')
  }
  const labelCol = params.labelCol ?? 0
  const byRow = new Map<number, ExtractedCellInput[]>()
  for (const c of params.cells) {
    const arr = byRow.get(c.row) ?? []
    arr.push(c)
    byRow.set(c.row, arr)
  }

  const entries: TapeEntry[] = []
  const totals: Array<{ cell: ExtractedCellInput; cents: number }> = []

  const sortedRows = Array.from(byRow.keys()).sort((a, b) => a - b)
  for (const r of sortedRows) {
    const rowCells = byRow.get(r) ?? []
    if (rowCells.some((c) => c.isHeader)) continue
    const lblCell = rowCells.find((c) => c.col === labelCol)
    const note = String(lblCell?.text ?? `Row ${r + 1}`).trim().slice(0, 64)

    for (const colIdx of params.selectedCols) {
      const vc = rowCells.find((c) => c.col === colIdx)
      if (!vc) continue
      const cents = parseExactCents(vc.text)
      if (cents === null) continue
      // A subtotal is neither an addend nor the stated total.
      if (vc.rowRole === 'subtotal') continue
      if (vc.rowRole === 'grand_total' || /^total\b/i.test(note)) {
        totals.push({ cell: vc, cents })
        continue
      }
      const line = centsToNativeTapeLine(cents)
      if (!line) continue
      const resolved = resolveCellTapeSource(session, params.pageId, vc, cents)
      // Two lines never claim the same printed occurrence.
      const source = resolved.status === 'linked' &&
        !entries.some((entry) => sameOccurrence(entry.source, resolved.source, session.pages))
        ? resolved.source
        : undefined
      entries.push({ ...line, note, ...(source ? { source } : {}) })
    }
  }

  if (entries.length === 0) {
    throw new Error('No numeric financial entries were found in the selected table column(s).')
  }

  const safeTitle = params.title.trim().slice(0, 28) || 'Extracted table'
  const created = addTape(session, {
    page: params.pageId,
    nx: params.nx ?? 0.78,
    ny: params.ny ?? 0.35,
    title: safeTitle,
    entries,
    ...(params.author ? { author: params.author } : {})
  })
  const createdTape = created.session.tapes!.find(tape => tape.id === created.id)!
  const fitError = tapeFitError(createdTape, session.pages.find(page => page.id === params.pageId))
  if (fitError) throw new Error(fitError)

  let nextSession = created.session
  let footingError: string | undefined
  let statedSourceLinked = false
  let statedTotalRaw: string | null = null

  if (totals.length > 1) {
    // Several total rows cannot be reduced to one stated figure without guessing.
    statedTotalRaw = null
    footingError = 'More than one total row was selected, so no stated total was compared. Compare each total on its own tape.'
  } else if (totals.length === 1) {
    const [{ cell, cents }] = totals
    statedTotalRaw = cell.text.trim()
    const resolved = resolveCellTapeSource(session, params.pageId, cell, cents)
    const statedSource = resolved.status === 'linked' &&
      !entries.some((entry) => sameOccurrence(entry.source, resolved.source, session.pages))
      ? resolved.source
      : undefined
    let compared = compareTapeToStated(nextSession, created.id, centsText(cents), statedSource)
    if (!('session' in compared) && statedSource && compared.error !== TAPE_FIT_ERROR) {
      // Keep the comparison (and any variance finding) even when the link is refused.
      compared = compareTapeToStated(nextSession, created.id, centsText(cents))
    } else if ('session' in compared && statedSource) {
      statedSourceLinked = true
    }
    if ('session' in compared) {
      nextSession = compared.session
    } else {
      if (compared.error === TAPE_FIT_ERROR) throw new Error(compared.error)
      footingError = compared.error
    }
  }

  return {
    session: nextSession,
    tapeId: created.id,
    addedEntries: entries.length,
    linkedEntries: entries.filter((entry) => entry.source).length,
    statedTotalRaw,
    statedSourceLinked,
    ...(footingError ? { footingError } : {})
  }
}

/**
 * Append extracted figures (from a column or single cell) to an EXISTING native
 * LedgerPDF Session tape via `pushTapeEntry`. Existing lines, their links, the
 * tape's footing and every footing exception are left untouched; a tape that
 * already records a stated-total comparison is refused by session.ts, and that
 * refusal is reported rather than counted.
 */
export function appendCellsToSessionTape(
  session: Session,
  tapeId: string,
  pageId: string,
  cells: readonly ExtractedCellInput[]
): { session: Session; addedEntries: number; linkedEntries: number; error?: string } {
  const tape = (session.tapes ?? []).find((t) => t.id === tapeId)
  if (!tape) return { session, addedEntries: 0, linkedEntries: 0, error: 'The native tape was not found.' }
  if (tape.footing) {
    return {
      session,
      addedEntries: 0,
      linkedEntries: 0,
      error: 'This tape already records a stated-total comparison. Start a new tape to add figures.'
    }
  }
  let next = session
  let added = 0
  let linked = 0
  for (const c of cells) {
    const cents = parseExactCents(c.text)
    if (cents === null) continue
    const line = centsToNativeTapeLine(cents)
    if (!line) continue
    const current = (next.tapes ?? []).find((t) => t.id === tapeId)
    if (!current) break
    const resolved = resolveCellTapeSource(next, pageId, c, cents)
    const source = resolved.status === 'linked' &&
      !current.entries.some((entry) => sameOccurrence(entry.source, resolved.source, session.pages))
      ? resolved.source
      : undefined
    const pushed = pushTapeEntry(next, tapeId, {
      ...line,
      note: `Row ${c.row + 1} Col ${c.col + 1}`,
      ...(source ? { source } : {})
    })
    if (pushed === next) continue
    next = pushed
    added += 1
    if (source) linked += 1
  }
  if (added > 0) {
    const updated = next.tapes!.find(item => item.id === tapeId)!
    const error = tapeFitError(updated, session.pages.find(page => page.id === tape.page))
    if (error) return { session, addedEntries: 0, linkedEntries: 0, error }
  }
  return { session: next, addedEntries: added, linkedEntries: linked }
}

/**
 * Edit or remove a line on an existing native Session tape, delegating to
 * authoritative `session.ts` functions (which preserve locked footed tapes
 * and open exceptions).
 */
export function editSessionTapeLine(
  session: Session,
  tapeId: string,
  index: number,
  patch: Partial<TapeEntry>
): Session {
  return updateTapeEntry(session, tapeId, index, patch)
}

export function deleteSessionTapeLine(
  session: Session,
  tapeId: string,
  index: number
): Session {
  return removeTapeEntry(session, tapeId, index)
}

/**
 * Mark a native LedgerPDF binder page Reviewed using `setPageStatus`.
 * LedgerPDF's `session.ts` preserves all existing open footing exceptions.
 */
export function markSessionPageReviewedPreservingExceptions(
  session: Session,
  pageId: string,
  reviewer: string
): Session {
  return setPageStatus(session, [pageId], 'reviewed', reviewer)
}

/**
 * Legacy helper retained for standalone pure-object unit tests.
 */
export function buildNativeTapeFromTableColumns(params: {
  tapeId: string
  title: string
  sourceId: string
  page: number
  cells: readonly ExtractedCellInput[]
  selectedCols: number[]
  labelCol?: number
  createdBy?: 'human' | 'agent-proposed'
}): NativeTape {
  const labelCol = params.labelCol ?? 0
  const byRow = new Map<number, ExtractedCellInput[]>()
  for (const c of params.cells) {
    const arr = byRow.get(c.row) ?? []
    arr.push(c)
    byRow.set(c.row, arr)
  }

  const entries: NativeTapeEntry[] = []
  let statedTotalCents: number | null = null
  let statedEvidence: NativeSourceEvidence | undefined

  const sortedRows = Array.from(byRow.keys()).sort((a, b) => a - b)
  for (const r of sortedRows) {
    const rowCells = byRow.get(r) ?? []
    if (rowCells.some((c) => c.isHeader)) continue
    const lblCell = rowCells.find((c) => c.col === labelCol)
    const caption = (lblCell?.text ?? `Row ${r + 1}`).trim()

    for (const colIdx of params.selectedCols) {
      const vc = rowCells.find((c) => c.col === colIdx)
      if (!vc) continue
      const cents = parseExactCents(vc.text)
      if (cents === null) continue
      const ev: NativeSourceEvidence | undefined = vc.sourceRef && isNormalizedRect(vc.sourceRef.box)
        ? {
            sourceId: params.sourceId,
            page: vc.sourceRef.pageIndex,
            rect: vc.sourceRef.box,
            fileSha256: vc.sourceRef.fileSha256,
            provenance: vc.sourceRef.provenance
          }
        : undefined
      if (vc.rowRole === 'grand_total') {
        statedTotalCents = (statedTotalCents ?? 0) + cents
        statedEvidence = ev
      } else if (vc.rowRole !== 'subtotal') {
        entries.push({
          value: Math.abs(cents) / 100,
          op: cents < 0 ? '-' : '+',
          caption,
          evidence: ev
        })
      }
    }
  }

  const computedTotalCents = computeTapeCents(entries)
  let footing: NativeFootingComparison | undefined
  if (statedTotalCents !== null) {
    const varianceCents = statedTotalCents - computedTotalCents
    footing = {
      statedTotalCents,
      computedTotalCents,
      varianceCents,
      status: varianceCents === 0 ? 'matched' : 'open',
      evidence: statedEvidence
    }
  }

  return {
    id: params.tapeId,
    title: params.title,
    page: params.page,
    entries,
    footing,
    createdBy: params.createdBy ?? 'human'
  }
}

export function markPageReviewedPreservingExceptions(
  state: NativeWorkpaperState,
  page: number,
  reviewer: string
): NativeWorkpaperState {
  return {
    ...state,
    revision: state.revision + 1,
    pageReviews: {
      ...state.pageReviews,
      [page]: { page, status: 'reviewed', reviewedBy: reviewer }
    },
    tapes: state.tapes,
    reviewHistory: [
      ...state.reviewHistory,
      {
        timestampUtc: new Date().toISOString(),
        actor: reviewer,
        action: 'mark_page_reviewed',
        detail: `Marked page ${page + 1} reviewed; open footing exceptions preserved unchanged.`
      }
    ]
  }
}

export function dispositionFootingException(
  state: NativeWorkpaperState,
  tapeId: string,
  disposition: 'resolved' | 'waived',
  reviewer: string,
  note: string
): NativeWorkpaperState {
  if (!note.trim()) throw new Error('A reviewer note is required to resolve or waive a footing exception.')
  return {
    ...state,
    revision: state.revision + 1,
    tapes: state.tapes.map((t) =>
      t.id === tapeId && t.footing
        ? { ...t, footing: { ...t.footing, status: disposition, reviewerNote: note.trim() } }
        : t
    ),
    reviewHistory: [
      ...state.reviewHistory,
      {
        timestampUtc: new Date().toISOString(),
        actor: reviewer,
        action: `exception_${disposition}`,
        tapeId,
        detail: note.trim()
      }
    ]
  }
}
