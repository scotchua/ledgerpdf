/**
 * DI-006: one conversion from the CURRENT Document Intelligence table to the
 * cells the native calculator tape bridge consumes.
 *
 * Both transfer actions (Tables "Send Col to Native Tape" and Workpapers
 * "Create Native Footing Tape" / "Append to Existing Tape") call
 * `buildTapeCellsFromTable`, so they always transfer the same matrix: the one
 * the reviewer is looking at, never the raw extraction behind it.
 *
 * Evidence carried over from the extraction is deliberately narrow:
 *
 *  - Every current cell is tied to an extracted cell only through its tracked
 *    origin (`TableSourceAlignment`), which the table editor reducers update
 *    in lockstep with the matrix. Cells are never paired by value, and equal
 *    dimensions are never taken as proof of alignment.
 *  - Splitting or merging rows, columns or cells clears the origin of every
 *    affected cell, and moving the table bounds or a divider marks the whole
 *    geometry as edited. Those cells keep no printed source.
 *  - A source ref survives only when the current text is exactly the
 *    extracted text of that same cell. A corrected figure (even by one cent)
 *    is a manual line.
 *  - Header and total roles follow aligned cells, edited or not.
 *  - Rows the reviewer marked as subtotals carry the subtotal role, whether
 *    or not the table is aligned, so they are never keyed as addends. A cell
 *    whose extracted role is already a subtotal or grand total keeps it.
 *  - A cleared cell transfers as empty. Nothing is read back from the raw
 *    extraction to fill it.
 *
 * The tape bridge (`tape-bridge.ts`) still verifies every remaining source ref
 * against the binder before linking it.
 */

import type { MergedCellSpan } from '../../../../shared/document-intelligence/types'
import type { ExtractedCellInput } from './tape-bridge'

/** [row, col] of the extracted cell a current cell came from. */
export type CellOrigin = readonly [number, number]

export interface TableSourceAlignment {
  /** Same shape as the current matrix; null where the origin is ambiguous. */
  origins: Array<Array<CellOrigin | null>>
  /** True once the table bounds or a divider moved away from the extraction. */
  geometryEdited: boolean
}

export interface ExtractedTableBaseline {
  /** Unique per extraction run; the table editor is keyed by it. */
  key: string
  filePath: string
  binderPageId: string | null
  tableId: string
  pageIndex: number
  matrix: string[][]
  cells: ExtractedCellInput[]
  headerRowCount: number
}

export interface CurrentTableInput {
  matrix: ReadonlyArray<ReadonlyArray<string>>
  headerRowCount: number
  mergedCells?: ReadonlyArray<MergedCellSpan>
  sourceAlignment?: TableSourceAlignment
  /** Current row indexes the reviewer marked as subtotals (editor-internal). */
  subtotalRows?: ReadonlyArray<number>
}

export type TableTransferResult =
  | {
      ok: true
      cells: ExtractedCellInput[]
      /** Figure cells that still carry their extracted source ref. */
      keptSourceRefs: number
      /** Figure cells whose extracted source ref was withheld. */
      droppedSourceRefs: number
      /** Plain-language explanations for the reviewer. */
      notes: string[]
    }
  | { ok: false; error: string }

/** Row roles the tape bridge never keys as addends. */
const TOTAL_ROLES: ReadonlySet<string> = new Set(['subtotal', 'grand_total'])

// ------------------------------------------------------------- alignment

export function identityAlignment(matrix: ReadonlyArray<ReadonlyArray<string>>): TableSourceAlignment {
  return {
    origins: matrix.map((row, r) => row.map((_, c) => [r, c] as const)),
    geometryEdited: false
  }
}

export function cloneAlignment(alignment: TableSourceAlignment | undefined): TableSourceAlignment | undefined {
  if (!alignment) return undefined
  return {
    origins: alignment.origins.map((row) => row.map((o) => (o ? ([o[0], o[1]] as const) : null))),
    geometryEdited: alignment.geometryEdited
  }
}

function isStringGrid(matrix: unknown): matrix is string[][] {
  if (!Array.isArray(matrix) || matrix.length === 0) return false
  const width = Array.isArray(matrix[0]) ? matrix[0].length : -1
  if (width <= 0) return false
  return matrix.every((row) => Array.isArray(row) && row.length === width && row.every((v) => typeof v === 'string'))
}

function sameShape(origins: unknown, matrix: ReadonlyArray<ReadonlyArray<string>>): boolean {
  return Array.isArray(origins) && origins.length === matrix.length &&
    origins.every((row, r) => Array.isArray(row) && row.length === matrix[r].length)
}

/** Valid marked subtotal rows for a table with `rows` rows. */
function markedSubtotalRows(subtotalRows: unknown, rows: number): Set<number> {
  const marked = new Set<number>()
  if (!Array.isArray(subtotalRows)) return marked
  for (const r of subtotalRows) {
    if (typeof r === 'number' && Number.isSafeInteger(r) && r >= 0 && r < rows) marked.add(r)
  }
  return marked
}

// ------------------------------------------------------- extraction input

function toCellInput(raw: any): ExtractedCellInput | null {
  if (!raw || typeof raw !== 'object') return null
  const row = Number(raw.row)
  const col = Number(raw.col)
  if (!Number.isSafeInteger(row) || !Number.isSafeInteger(col) || row < 0 || col < 0) return null
  const rowSpan = raw.rowSpan === undefined ? 1 : Number(raw.rowSpan)
  const colSpan = raw.colSpan === undefined ? 1 : Number(raw.colSpan)
  return {
    row,
    col,
    text: typeof raw.text === 'string' ? raw.text : String(raw.text ?? ''),
    isHeader: Boolean(raw.isHeader),
    ...(typeof raw.rowRole === 'string' ? { rowRole: raw.rowRole } : {}),
    rowSpan,
    colSpan,
    sourceRef: raw.sourceRef && typeof raw.sourceRef === 'object' ? raw.sourceRef : null
  }
}

function isHeaderCell(cell: ExtractedCellInput): boolean {
  return Boolean(cell.isHeader) || cell.rowRole === 'header'
}

/**
 * Bind one engine-extracted table (`document_tables_extract` item) to the file
 * and binder page it was extracted for. Returns null when the payload has no
 * rectangular text matrix.
 */
export function baselineFromExtractedTable(
  item: any,
  binding: { key: string; filePath: string; binderPageId: string | null }
): ExtractedTableBaseline | null {
  if (!item || typeof item !== 'object' || !isStringGrid(item.matrix)) return null
  const matrix = (item.matrix as string[][]).map((row) => [...row])
  const cells: ExtractedCellInput[] = (Array.isArray(item.cells) ? item.cells : [])
    .map(toCellInput)
    .filter((c: ExtractedCellInput | null): c is ExtractedCellInput =>
      c !== null && c.row < matrix.length && c.col < matrix[c.row].length)
  let headerRowCount = 0
  while (headerRowCount < matrix.length && cells.some((c) => c.row === headerRowCount && isHeaderCell(c))) {
    headerRowCount += 1
  }
  const pageIndex = Number(item.pageIndex)
  return {
    key: binding.key,
    filePath: binding.filePath,
    binderPageId: binding.binderPageId,
    tableId: typeof item.tableId === 'string' && item.tableId ? item.tableId : 'tbl-1',
    pageIndex: Number.isSafeInteger(pageIndex) && pageIndex >= 0 ? pageIndex : 0,
    matrix,
    cells,
    headerRowCount
  }
}

// -------------------------------------------------------------- transfer

interface BaselineSlot {
  cell?: ExtractedCellInput
  /** False when the slot is covered by several cells or a spanning cell. */
  unambiguous: boolean
}

function indexBaseline(baseline: ExtractedTableBaseline): Map<string, BaselineSlot> {
  const slots = new Map<string, BaselineSlot>()
  for (const cell of baseline.cells) {
    const key = `${cell.row}:${cell.col}`
    const spanned = (cell.rowSpan ?? 1) !== 1 || (cell.colSpan ?? 1) !== 1
    const existing = slots.get(key)
    if (existing) {
      // Two extracted cells claim one position: neither is trusted.
      slots.set(key, { cell: undefined, unambiguous: false })
      continue
    }
    const consistent = baseline.matrix[cell.row]?.[cell.col] === cell.text
    slots.set(key, { cell, unambiguous: !spanned && consistent })
  }
  return slots
}

/** Loose amount shape, used only to count figures for reviewer notes; the bridge parses exactly. */
function looksLikeAmount(text: string): boolean {
  return /^[\s($£€＄﹩\-−–]*[0-9][0-9,]*(?:\.[0-9]+)?[\s)\-−–]*$|^[\s($£€\-−–]*\.[0-9]+[\s)\-−–]*$/.test(text)
}

/**
 * The single conversion used by every native tape transfer. `current` is the
 * table as edited now; `baseline` is the extraction it was loaded from.
 */
export function buildTapeCellsFromTable(
  baseline: ExtractedTableBaseline | null,
  current: CurrentTableInput
): TableTransferResult {
  if (!baseline) {
    return {
      ok: false,
      error: 'No extracted table is loaded for the current document. Extract tables first, then send figures to a native tape.'
    }
  }
  if (!isStringGrid(baseline.matrix)) {
    return { ok: false, error: 'The extracted table has no readable grid, so nothing was sent to the native tape.' }
  }
  if (!isStringGrid(current.matrix)) {
    return {
      ok: false,
      error: 'The edited table is not a rectangular grid of cells, so nothing was sent to the native tape. Undo the last structural edit or extract the table again.'
    }
  }
  const matrix = current.matrix
  const rows = matrix.length
  const headerRowCount = Number.isSafeInteger(current.headerRowCount)
    ? Math.max(0, Math.min(rows, current.headerRowCount))
    : 0
  const subtotalRows = markedSubtotalRows(current.subtotalRows, rows)

  const notes: string[] = []
  const alignment = current.sourceAlignment
  const aligned = Boolean(alignment) && sameShape(alignment?.origins, matrix)
  if (!aligned) {
    notes.push('The edited table could not be matched cell by cell to the extraction, so every figure was sent as a manual line without header or total roles from the extraction.')
  }
  const geometryEdited = aligned && Boolean(alignment?.geometryEdited)
  if (geometryEdited) {
    notes.push('The table bounds or dividers were moved, so no printed source links were carried over. Every figure is a manual line.')
  }

  // Resolve each current cell to at most one extracted cell.
  const origins: Array<Array<CellOrigin | null>> = matrix.map((row) => row.map(() => null))
  if (aligned && alignment) {
    const claims = new Map<string, number>()
    alignment.origins.forEach((row, r) => row.forEach((o, c) => {
      const pair: unknown = o
      if (!Array.isArray(pair) || pair.length !== 2) return
      const [br, bc] = pair as [unknown, unknown]
      if (typeof br !== 'number' || typeof bc !== 'number') return
      if (!Number.isSafeInteger(br) || !Number.isSafeInteger(bc) || br < 0 || bc < 0) return
      if (br >= baseline.matrix.length || bc >= baseline.matrix[br].length) return
      origins[r][c] = [br, bc]
      const key = `${br}:${bc}`
      claims.set(key, (claims.get(key) ?? 0) + 1)
    }))
    // An extracted cell claimed twice is ambiguous for both claimants.
    origins.forEach((row, r) => row.forEach((o, c) => {
      if (o && (claims.get(`${o[0]}:${o[1]}`) ?? 0) > 1) origins[r][c] = null
    }))
    // Cells inside a merged span have no single printed origin.
    for (const span of current.mergedCells ?? []) {
      for (let r = Math.max(0, span.row); r < Math.min(rows, span.row + span.rowSpan); r++) {
        for (let c = Math.max(0, span.col); c < Math.min(matrix[r].length, span.col + span.colSpan); c++) {
          origins[r][c] = null
        }
      }
    }
  }

  const slots = indexBaseline(baseline)
  const cells: ExtractedCellInput[] = []
  let kept = 0
  let edited = 0
  let structural = 0
  let unaligned = 0
  let geometry = 0
  let markedSubtotalFigures = 0

  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < matrix[r].length; c++) {
      const text = matrix[r][c]
      const origin = origins[r][c]
      const slot = origin ? slots.get(`${origin[0]}:${origin[1]}`) : undefined
      const base = slot?.unambiguous ? slot.cell : undefined
      const untouched = origin !== null && text === baseline.matrix[origin[0]][origin[1]]

      const isHeader = r < headerRowCount || (base ? isHeaderCell(base) : false)
      const baseRole = base?.rowRole
      // A marked subtotal row is never an addend; an extracted total role is kept as is.
      const markedSubtotal = subtotalRows.has(r) && !isHeader
      const rowRole = markedSubtotal && !(baseRole && TOTAL_ROLES.has(baseRole)) ? 'subtotal' : baseRole
      const keepRef = Boolean(base?.sourceRef) && untouched && !geometryEdited
      const sourceRef = keepRef && base?.sourceRef
        ? { ...base.sourceRef, box: [...base.sourceRef.box] as [number, number, number, number] }
        : null

      cells.push({
        row: r,
        col: c,
        text,
        isHeader,
        ...(rowRole ? { rowRole } : {}),
        sourceRef
      })

      if (isHeader || !looksLikeAmount(text)) continue
      if (markedSubtotal) markedSubtotalFigures += 1
      if (sourceRef) {
        kept += 1
      } else if (!aligned) {
        unaligned += 1
      } else if (!origin) {
        structural += 1
      } else if (!untouched) {
        edited += 1
      } else if (geometryEdited && slot?.cell?.sourceRef) {
        geometry += 1
      }
    }
  }

  if (edited > 0) {
    notes.push(`${edited} corrected figure${edited === 1 ? '' : 's'} ${edited === 1 ? 'was' : 'were'} sent as manual line${edited === 1 ? '' : 's'}, without a printed source.`)
  }
  if (structural > 0) {
    notes.push(`${structural} figure${structural === 1 ? '' : 's'} in split or merged rows, columns or cells ${structural === 1 ? 'was' : 'were'} sent as manual line${structural === 1 ? '' : 's'}.`)
  }
  if (markedSubtotalFigures > 0) {
    notes.push(`${markedSubtotalFigures} figure${markedSubtotalFigures === 1 ? '' : 's'} in rows marked as subtotals ${markedSubtotalFigures === 1 ? 'was' : 'were'} sent as subtotal${markedSubtotalFigures === 1 ? '' : 's'}, never as tape lines.`)
  }

  return {
    ok: true,
    cells,
    keptSourceRefs: kept,
    droppedSourceRefs: edited + structural + unaligned + geometry,
    notes
  }
}

/**
 * Figures to append to an existing tape from the same converted cells: the
 * selected columns of data rows only. Header rows, subtotals and total rows
 * (by role or a "Total" label, as tape creation reads them) are never
 * appended as addends. A column selected more than once is appended once, in
 * the order it was first selected; equal figures in different cells are all
 * kept.
 */
export function selectAppendCells(
  cells: readonly ExtractedCellInput[],
  selectedCols: readonly number[],
  labelCol = 0
): ExtractedCellInput[] {
  const cols: number[] = []
  const seen = new Set<number>()
  for (const col of selectedCols) {
    if (seen.has(col)) continue
    seen.add(col)
    cols.push(col)
  }
  const byRow = new Map<number, ExtractedCellInput[]>()
  for (const cell of cells) {
    const list = byRow.get(cell.row) ?? []
    list.push(cell)
    byRow.set(cell.row, list)
  }
  const picked: ExtractedCellInput[] = []
  for (const row of Array.from(byRow.keys()).sort((a, b) => a - b)) {
    const rowCells = byRow.get(row) ?? []
    if (rowCells.some((c) => c.isHeader)) continue
    const label = String(rowCells.find((c) => c.col === labelCol)?.text ?? '').trim()
    if (/^total\b/i.test(label)) continue
    for (const col of cols) {
      const cell = rowCells.find((c) => c.col === col)
      if (!cell || cell.rowRole === 'subtotal' || cell.rowRole === 'grand_total') continue
      picked.push(cell)
    }
  }
  return picked
}

/** True when the current table differs in any way from the extraction it was loaded from. */
export function tableDiffersFromExtraction(baseline: ExtractedTableBaseline, current: CurrentTableInput): boolean {
  if (current.headerRowCount !== baseline.headerRowCount) return true
  if ((current.mergedCells ?? []).length > 0) return true
  if (markedSubtotalRows(current.subtotalRows, current.matrix.length).size > 0) return true
  const alignment = current.sourceAlignment
  if (!alignment || alignment.geometryEdited || !sameShape(alignment.origins, current.matrix)) return true
  if (current.matrix.length !== baseline.matrix.length) return true
  return current.matrix.some((row, r) =>
    row.length !== baseline.matrix[r].length ||
    row.some((text, c) => {
      const o = alignment.origins[r][c]
      return text !== baseline.matrix[r][c] || !o || o[0] !== r || o[1] !== c
    }))
}
