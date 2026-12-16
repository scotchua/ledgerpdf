/**
 * Behavioral checks for corrected-table structure on native tape transfers:
 * tracked subtotal rows, merged-span and row-index remapping on divider
 * inserts and joins, and duplicate column selection on append.
 *
 * Run from app/:
 *   npx esbuild scripts/verify-table-structure.ts --bundle --platform=node \
 *     --format=cjs --outfile=out/verify-table-structure.cjs --log-level=warning \
 *     && node out/verify-table-structure.cjs
 *
 * Synthetic tables only: no GUI, no engine process, no network, no files.
 */
import assert from 'node:assert/strict'
import {
  addColumnBoundary,
  addRowBoundary,
  cloneConfig,
  createInitialTableEditorState,
  deserializeTableConfig,
  isSubtotalRow,
  mergeCells,
  redoTableEdit,
  removeColumnBoundary,
  removeRowBoundary,
  serializeTableConfig,
  splitMergedCell,
  toggleSubtotalRow,
  toPublicTableConfig,
  undoTableEdit,
  type TableEditorState,
  type TrackedTableConfig
} from '../src/renderer/src/components/DocumentIntelligence/table-editor-model'
import {
  baselineFromExtractedTable,
  buildTapeCellsFromTable,
  selectAppendCells,
  tableDiffersFromExtraction,
  type ExtractedTableBaseline
} from '../src/renderer/src/components/DocumentIntelligence/table-transfer'
import {
  appendCellsToSessionTape,
  createSessionTapeFromTableColumns,
  type ExtractedCellInput
} from '../src/renderer/src/components/DocumentIntelligence/tape-bridge'
import { addTape, type Session, type SourceDoc, type Tape } from '../src/renderer/src/session'
import type { MergedCellSpan } from '../src/shared/document-intelligence/types'

let failures = 0
let passed = 0
function check(name: string, fn: () => void): void {
  try {
    fn()
    passed += 1
  } catch (error) {
    failures += 1
    console.error(`FAIL ${name}\n  ${error instanceof Error ? error.stack ?? error.message : String(error)}`)
  }
}

// ---------------------------------------------------------------- fixtures

const SHA_A = 'a'.repeat(64)

function pdf(id: string, sha: string, nPages: number): SourceDoc {
  return { id, path: `${id}.pdf`, name: `${id}.pdf`, nPages, kind: 'pdf', fingerprint: { sha256: sha, size: 1, mtime_ns: 0 }, outline: [] }
}

function session(): Session {
  return {
    formatVersion: 14,
    sources: [pdf('srcA', SHA_A, 1)],
    pages: [{ id: 'pA0', source: 'srcA', index: 0, rotate: 0 }],
    seq: 10
  }
}

/** A distinct, valid native box per extracted cell. */
function refFor(r: number, c: number): NonNullable<ExtractedCellInput['sourceRef']> {
  const x0 = 0.1 + c * 0.15
  const y0 = 0.05 + r * 0.05
  return { fileSha256: SHA_A, pageIndex: 0, box: [x0, y0, x0 + 0.1, y0 + 0.03], provenance: 'extracted' }
}

/** Synthetic extraction: header rows, optional row roles, a printed source on every data figure cell. */
function baselineOf(matrix: string[][], roles: Record<number, string> = {}, headerRows = 1): ExtractedTableBaseline {
  const cells = matrix.flatMap((row, r) => row.map((text, c) => ({
    row: r,
    col: c,
    text,
    isHeader: r < headerRows,
    ...(roles[r] ? { rowRole: roles[r] } : {}),
    sourceRef: r >= headerRows && c > 0 ? refFor(r, c) : null
  })))
  const baseline = baselineFromExtractedTable(
    { tableId: 'tbl-1', pageIndex: 0, matrix, cells },
    { key: 'synthetic', filePath: 'synthetic.pdf', binderPageId: 'pA0' }
  )
  assert.ok(baseline)
  return baseline
}

function stateOf(matrix: string[][], mergedCells: MergedCellSpan[] = []): TableEditorState {
  return createInitialTableEditorState(matrix, { headerRowCount: 1, mergedCells })
}

function transfer(baseline: ExtractedTableBaseline, config: TrackedTableConfig): ExtractedCellInput[] {
  const result = buildTapeCellsFromTable(baseline, config)
  assert.ok(result.ok, result.ok ? '' : result.error)
  return result.cells
}

function at(cells: readonly ExtractedCellInput[], r: number, c: number): ExtractedCellInput {
  const found = cells.find((cell) => cell.row === r && cell.col === c)
  assert.ok(found, `cell ${r}:${c} exists`)
  return found
}

function tapeOf(s: Session, id: string): Tape {
  const tape = s.tapes?.find((t) => t.id === id)
  assert.ok(tape, `tape ${id} exists`)
  return tape
}

function openTape(): { session: Session; id: string } {
  return addTape(session(), { page: 'pA0', nx: 0.5, ny: 0.5, title: 'Open', entries: [] })
}

// ------------------------------------------------------- 1. subtotal rows

const OPERATING = [
  ['Account', 'Amount'],
  ['Rent', '1,000.00'],
  ['Repairs', '500.00'],
  ['Subtotal operating', '1,500.00'],
  ['Interest', '250.00'],
  ['Total', '1,750.00']
]

check('a marked subtotal row is a tracked edit with undo and redo', () => {
  const s0 = stateOf(OPERATING)
  const s1 = toggleSubtotalRow(s0, 3)
  assert.deepEqual(s1.config.subtotalRows, [3])
  assert.ok(isSubtotalRow(s1.config, 3))
  assert.equal(s1.undoStack.length, 1)
  assert.equal(s0.config.subtotalRows, undefined, 'the previous state is not mutated')
  const undone = undoTableEdit(s1)
  assert.equal(undone.config.subtotalRows, undefined)
  const redone = redoTableEdit(undone)
  assert.deepEqual(redone.config.subtotalRows, [3])
  assert.deepEqual(toggleSubtotalRow(redone, 3).config.subtotalRows, undefined)
  assert.equal(toggleSubtotalRow(s0, 99), s0, 'an out-of-range row is ignored')
  assert.equal(toggleSubtotalRow(s0, -1), s0)
})

check('a marked subtotal transfers with the subtotal role and never becomes a create operand', () => {
  const baseline = baselineOf(OPERATING, { 5: 'grand_total' })
  const unmarked = stateOf(OPERATING)
  const before = createSessionTapeFromTableColumns(session(), { pageId: 'pA0', title: 'Op', cells: transfer(baseline, unmarked.config), selectedCols: [1] })
  assert.equal(before.addedEntries, 4, 'without the mark the subtotal is keyed, which is the bug')

  const marked = toggleSubtotalRow(unmarked, 3)
  const cells = transfer(baseline, marked.config)
  assert.equal(at(cells, 3, 0).rowRole, 'subtotal')
  assert.equal(at(cells, 3, 1).rowRole, 'subtotal')
  assert.deepEqual(at(cells, 3, 1).sourceRef, refFor(3, 1), 'marking a row keeps its printed source')
  assert.equal(at(cells, 5, 1).rowRole, 'grand_total')
  const res = createSessionTapeFromTableColumns(session(), { pageId: 'pA0', title: 'Op', cells, selectedCols: [1] })
  const tape = tapeOf(res.session, res.tapeId)
  assert.deepEqual(tape.entries.map((e) => e.value), [1000, 500, 250])
  assert.equal(res.linkedEntries, 3)
  assert.equal(tape.footing?.expectedCents, 175000)
  assert.equal((res.session.footingExceptions ?? []).length, 0)
})

check('a marked subtotal is never appended', () => {
  const baseline = baselineOf(OPERATING, { 5: 'grand_total' })
  const marked = toggleSubtotalRow(stateOf(OPERATING), 3)
  const picks = selectAppendCells(transfer(baseline, marked.config), [1])
  assert.deepEqual(picks.map((c) => c.text), ['1,000.00', '500.00', '250.00'])
  const { session: s, id } = openTape()
  const res = appendCellsToSessionTape(s, id, 'pA0', picks)
  assert.equal(res.addedEntries, 3)
  assert.deepEqual(tapeOf(res.session, id).entries.map((e) => e.value), [1000, 500, 250])
})

check('a marked row labelled Total is a subtotal, not a second stated total', () => {
  const matrix = OPERATING.map((row, r) => (r === 3 ? ['Total operating', row[1]] : [...row]))
  const baseline = baselineOf(matrix, { 5: 'grand_total' })
  const unmarked = createSessionTapeFromTableColumns(session(), { pageId: 'pA0', title: 'Op', cells: transfer(baseline, stateOf(matrix).config), selectedCols: [1] })
  assert.ok(unmarked.footingError, 'two total rows are refused without the mark')
  const marked = toggleSubtotalRow(stateOf(matrix), 3)
  const res = createSessionTapeFromTableColumns(session(), { pageId: 'pA0', title: 'Op', cells: transfer(baseline, marked.config), selectedCols: [1] })
  assert.equal(res.footingError, undefined)
  assert.equal(res.statedTotalRaw, '1,750.00')
  assert.equal(tapeOf(res.session, res.tapeId).footing?.expectedCents, 175000)
})

check('original total roles are respected when marked or unmarked', () => {
  const baseline = baselineOf(OPERATING, { 3: 'subtotal', 5: 'grand_total' })
  const s0 = stateOf(OPERATING)
  // Unmarked: the extracted subtotal role still holds.
  assert.equal(at(transfer(baseline, s0.config), 3, 1).rowRole, 'subtotal')
  // Marking the grand total row keeps it the stated total, never an addend.
  const markedTotal = toggleSubtotalRow(s0, 5)
  const cells = transfer(baseline, markedTotal.config)
  assert.equal(at(cells, 5, 1).rowRole, 'grand_total')
  const res = createSessionTapeFromTableColumns(session(), { pageId: 'pA0', title: 'Op', cells, selectedCols: [1] })
  assert.deepEqual(tapeOf(res.session, res.tapeId).entries.map((e) => e.value), [1000, 500, 250])
  assert.equal(res.statedTotalRaw, '1,750.00')
  // A marked header row stays a header with no role.
  const header = transfer(baseline, toggleSubtotalRow(s0, 0).config)
  assert.equal(at(header, 0, 1).isHeader, true)
  assert.equal(at(header, 0, 1).rowRole, undefined)
})

check('a marked subtotal holds even when the table is no longer aligned', () => {
  const baseline = baselineOf(OPERATING, { 5: 'grand_total' })
  const marked = toggleSubtotalRow(stateOf(OPERATING), 3)
  const unaligned = cloneConfig(marked.config)
  delete unaligned.sourceAlignment
  const cells = transfer(baseline, unaligned)
  assert.equal(at(cells, 3, 1).rowRole, 'subtotal')
  assert.equal(at(cells, 3, 1).sourceRef, null)
  const res = createSessionTapeFromTableColumns(session(), { pageId: 'pA0', title: 'Op', cells, selectedCols: [1] })
  assert.deepEqual(tapeOf(res.session, res.tapeId).entries.map((e) => e.value), [1000, 500, 250])
  assert.equal(res.linkedEntries, 0)
})

check('subtotal marks survive save and reopen and a restored session, but never leave the editor', () => {
  const baseline = baselineOf(OPERATING, { 5: 'grand_total' })
  const marked = toggleSubtotalRow(stateOf(OPERATING), 3)
  // Save Config captures the tracked config; Reopen restores it after later edits.
  const saved = cloneConfig(marked.config)
  assert.notEqual(saved.subtotalRows, marked.config.subtotalRows, 'the saved draft does not alias the live config')
  const later = toggleSubtotalRow(marked, 3)
  assert.equal(later.config.subtotalRows, undefined)
  const reopened: TableEditorState = { config: cloneConfig(saved), undoStack: [...later.undoStack, cloneConfig(later.config)], redoStack: [] }
  assert.deepEqual(reopened.config.subtotalRows, [3])
  assert.equal(at(transfer(baseline, reopened.config), 3, 1).rowRole, 'subtotal')
  assert.equal(undoTableEdit(reopened).config.subtotalRows, undefined)
  // Workpapers tab switching remounts the editor from the reported state.
  const restored = structuredClone(marked)
  assert.equal(at(transfer(baseline, restored.config), 3, 1).rowRole, 'subtotal')
  assert.deepEqual(toggleSubtotalRow(restored, 4).config.subtotalRows, [3, 4])
  // Saved, exported and engine-bound configs carry no private fields.
  const pub = toPublicTableConfig(marked.config)
  assert.equal('subtotalRows' in pub, false)
  assert.equal('sourceAlignment' in pub, false)
  const json = serializeTableConfig(marked.config)
  assert.equal(json.includes('subtotalRows'), false)
  assert.equal(json.includes('sourceAlignment'), false)
  const parsed = deserializeTableConfig(JSON.stringify({ ...JSON.parse(json), subtotalRows: [1], sourceAlignment: { origins: [], geometryEdited: false } }))
  assert.equal('subtotalRows' in parsed, false)
  assert.equal('sourceAlignment' in parsed, false)
  // Transfer cells carry only the bridge fields.
  for (const c of transfer(baseline, marked.config)) {
    for (const key of Object.keys(c)) assert.ok(['row', 'col', 'text', 'isHeader', 'rowRole', 'sourceRef'].includes(key), key)
  }
  assert.ok(tableDiffersFromExtraction(baseline, marked.config))
  assert.equal(tableDiffersFromExtraction(baseline, stateOf(OPERATING).config), false)
  const result = buildTapeCellsFromTable(baseline, marked.config)
  assert.ok(result.ok && result.notes.some((n) => /marked as subtotal/.test(n)))
})

// --------------------------------------------- 2. structural remapping

const ABC = [['Account', 'Amount'], ['A', '100.00'], ['B', '200.00'], ['C', '300.00']]

check('inserting a header row divider above merged B keeps A linked at row 2', () => {
  const baseline = baselineOf(ABC)
  const merged = mergeCells(stateOf(ABC), 2, 0, 1, 2)
  assert.deepEqual(merged.config.mergedCells, [{ row: 2, col: 0, rowSpan: 1, colSpan: 2 }])
  const split = addRowBoundary(merged, 0.2)
  assert.deepEqual(split.config.matrix, [['Account', 'Amount'], ['', ''], ['A', '100.00'], ['B 200.00', ''], ['C', '300.00']])
  assert.deepEqual(split.config.mergedCells, [{ row: 3, col: 0, rowSpan: 1, colSpan: 2 }])
  assert.equal(split.config.headerRowCount, 2, 'both halves of the split header stay headers')
  const result = buildTapeCellsFromTable(baseline, split.config)
  assert.ok(result.ok)
  assert.deepEqual(at(result.cells, 2, 1).sourceRef, refFor(1, 1), "A's original link survives at row 2")
  assert.deepEqual(at(result.cells, 4, 1).sourceRef, refFor(3, 1))
  assert.equal(result.keptSourceRefs, 2)
  const res = createSessionTapeFromTableColumns(session(), { pageId: 'pA0', title: 'ABC', cells: result.cells, selectedCols: [1] })
  const tape = tapeOf(res.session, res.tapeId)
  assert.deepEqual(tape.entries.map((e) => [e.value, e.note]), [[100, 'A'], [300, 'C']])
  assert.equal(res.linkedEntries, 2)
  // Undo puts the merge and A back where they were.
  const undone = undoTableEdit(split)
  assert.deepEqual(undone.config.mergedCells, [{ row: 2, col: 0, rowSpan: 1, colSpan: 2 }])
  assert.deepEqual(at(transfer(baseline, undone.config), 1, 1).sourceRef, refFor(1, 1))
  assert.deepEqual(redoTableEdit(undone).config.mergedCells, [{ row: 3, col: 0, rowSpan: 1, colSpan: 2 }])
})

check('joining rows above a merge shifts it up and keeps the row below linked', () => {
  const matrix = [...ABC, ['D', '400.00']]
  const baseline = baselineOf(matrix)
  const merged = mergeCells(stateOf(matrix), 3, 0, 1, 2)
  const joined = removeRowBoundary(merged, 2)
  assert.deepEqual(joined.config.matrix.map((r) => r[0]), ['Account', 'A B', 'C 300.00', 'D'])
  assert.deepEqual(joined.config.mergedCells, [{ row: 2, col: 0, rowSpan: 1, colSpan: 2 }])
  const cells = transfer(baseline, joined.config)
  assert.deepEqual(at(cells, 3, 1).sourceRef, refFor(4, 1))
  assert.equal(at(cells, 1, 1).sourceRef, null, 'the joined row has no single printed source')
})

const QUARTERS = [
  ['Account', 'Q1', 'Q2', 'Q3'],
  ['A', '10.00', '20.00', '30.00'],
  ['B', '11.00', '21.00', '31.00'],
  ['C', '12.00', '22.00', '32.00']
]

check('joining columns before a loaded merge shifts it left without stripping or restoring links', () => {
  const baseline = baselineOf(QUARTERS)
  const s0 = stateOf(QUARTERS, [{ row: 1, col: 2, rowSpan: 2, colSpan: 1 }])
  assert.equal(at(transfer(baseline, s0.config), 1, 2).sourceRef, null)
  const joined = removeColumnBoundary(s0, 1)
  assert.deepEqual(joined.config.matrix[1], ['A 10.00', '20.00', '30.00'])
  assert.deepEqual(joined.config.mergedCells, [{ row: 1, col: 1, rowSpan: 2, colSpan: 1 }])
  const cells = transfer(baseline, joined.config)
  assert.deepEqual(at(cells, 1, 2).sourceRef, refFor(1, 3))
  assert.deepEqual(at(cells, 2, 2).sourceRef, refFor(2, 3))
  assert.equal(at(cells, 1, 1).sourceRef, null, 'merged cells are not restored')
  assert.equal(at(cells, 2, 1).sourceRef, null)
  assert.deepEqual(at(cells, 3, 1).sourceRef, refFor(3, 2))
})

check('inserting a column before a loaded merge shifts it right', () => {
  const baseline = baselineOf(QUARTERS)
  const s0 = stateOf(QUARTERS, [{ row: 1, col: 2, rowSpan: 1, colSpan: 2 }])
  const split = addColumnBoundary(s0, 0.2)
  assert.deepEqual(split.config.matrix[1], ['A', '', '10.00', '20.00', '30.00'])
  assert.deepEqual(split.config.mergedCells, [{ row: 1, col: 3, rowSpan: 1, colSpan: 2 }])
  const cells = transfer(baseline, split.config)
  assert.deepEqual(at(cells, 1, 2).sourceRef, refFor(1, 1))
  assert.equal(at(cells, 1, 3).sourceRef, null)
  assert.equal(at(cells, 1, 4).sourceRef, null, 'a shifted merged cell does not regain its link')
  assert.deepEqual(at(cells, 2, 4).sourceRef, refFor(2, 3))
})

check('a divider through a merge grows the span, clears its origins and a later split restores nothing', () => {
  const baseline = baselineOf(ABC)
  const s0 = stateOf(ABC, [{ row: 1, col: 1, rowSpan: 2, colSpan: 1 }])
  const split = addRowBoundary(s0, 0.38)
  assert.deepEqual(split.config.matrix.map((r) => r[1]), ['Amount', '100.00', '', '200.00', '300.00'])
  assert.deepEqual(split.config.mergedCells, [{ row: 1, col: 1, rowSpan: 3, colSpan: 1 }])
  const unmerged = splitMergedCell(split, 1, 1)
  assert.deepEqual(unmerged.config.mergedCells, [])
  const cells = transfer(baseline, unmerged.config)
  assert.equal(at(cells, 1, 1).sourceRef, null)
  assert.equal(at(cells, 3, 1).sourceRef, null)
  assert.deepEqual(at(cells, 4, 1).sourceRef, refFor(3, 1))
  // Splitting a loaded merge directly restores nothing either.
  const direct = transfer(baseline, splitMergedCell(s0, 1, 1).config)
  assert.equal(at(direct, 2, 1).sourceRef, null)
})

check('a join that half covers a merge drops it conservatively', () => {
  const baseline = baselineOf(ABC)
  const loaded = stateOf(ABC, [{ row: 2, col: 0, rowSpan: 1, colSpan: 2 }])
  const below = removeRowBoundary(loaded, 3)
  assert.deepEqual(below.config.mergedCells, [])
  const belowCells = transfer(baseline, below.config)
  assert.equal(at(belowCells, 2, 1).sourceRef, null)
  assert.deepEqual(at(belowCells, 1, 1).sourceRef, refFor(1, 1))
  const above = removeRowBoundary(loaded, 2)
  assert.deepEqual(above.config.mergedCells, [])
  const aboveCells = transfer(baseline, above.config)
  assert.equal(at(aboveCells, 1, 1).sourceRef, null)
  assert.deepEqual(at(aboveCells, 2, 1).sourceRef, refFor(3, 1))
  // A join inside a span shrinks it; a 1x1 remainder is no longer a merge.
  assert.deepEqual(removeRowBoundary(stateOf(ABC, [{ row: 1, col: 1, rowSpan: 2, colSpan: 1 }]), 2).config.mergedCells, [])
  assert.deepEqual(removeRowBoundary(stateOf(ABC, [{ row: 1, col: 0, rowSpan: 3, colSpan: 2 }]), 2).config.mergedCells,
    [{ row: 1, col: 0, rowSpan: 2, colSpan: 2 }])
})

const WITH_SUB = [['Account', 'Amount'], ['A', '100.00'], ['B', '200.00'], ['Sub', '300.00'], ['C', '50.00']]

check('subtotal row indexes and header rows follow divider inserts and joins', () => {
  const baseline = baselineOf(WITH_SUB)
  const marked = toggleSubtotalRow(stateOf(WITH_SUB), 3)
  const headerSplit = addRowBoundary(marked, 0.2)
  assert.deepEqual(headerSplit.config.subtotalRows, [4])
  assert.equal(headerSplit.config.headerRowCount, 2)
  const cells = transfer(baseline, headerSplit.config)
  assert.equal(at(cells, 4, 1).rowRole, 'subtotal')
  assert.deepEqual(at(cells, 4, 1).sourceRef, refFor(3, 1))
  assert.deepEqual(selectAppendCells(cells, [1]).map((c) => c.text), ['100.00', '200.00', '50.00'])
  assert.equal(removeRowBoundary(headerSplit, 1).config.headerRowCount, 1, 'two joined header rows are one header row')
  assert.deepEqual(removeRowBoundary(marked, 2).config.subtotalRows, [2], 'a join above shifts the mark up')
  assert.deepEqual(addRowBoundary(marked, 0.62).config.subtotalRows, [3, 4], 'both halves of a split subtotal stay marked')
  assert.deepEqual(removeRowBoundary(marked, 4).config.subtotalRows, [3], 'joined with the row below')
  assert.deepEqual(removeRowBoundary(marked, 3).config.subtotalRows, [2], 'joined with the row above')
  assert.deepEqual(addColumnBoundary(marked, 0.3).config.subtotalRows, [3], 'column edits leave row marks alone')
  assert.deepEqual(undoTableEdit(headerSplit).config.subtotalRows, [3])
})

// -------------------------------------------- 3. duplicate append columns

const EQUALS = [['Account', 'Q1', 'Q2'], ['A', '100.00', '100.00'], ['B', '100.00', '40.00'], ['Total', '200.00', '140.00']]

check('a column selected twice is appended once, in first-selected order', () => {
  const baseline = baselineOf(EQUALS, { 3: 'grand_total' })
  const cells = transfer(baseline, stateOf(EQUALS).config)
  const once = selectAppendCells(cells, [1, 1])
  assert.deepEqual(once.map((c) => [c.row, c.col]), [[1, 1], [2, 1]], 'distinct equal figures are both kept')
  const ordered = selectAppendCells(cells, [2, 1, 2])
  assert.deepEqual(ordered.map((c) => [c.row, c.col]), [[1, 2], [1, 1], [2, 2], [2, 1]])
  assert.equal(selectAppendCells(cells, [1, 2, 1, 2]).length, 4)
  const { session: s, id } = openTape()
  const res = appendCellsToSessionTape(s, id, 'pA0', once)
  assert.equal(res.addedEntries, 2)
  assert.equal(res.linkedEntries, 2)
  assert.deepEqual(tapeOf(res.session, id).entries.map((e) => e.value), [100, 100])
})

check('duplicate columns stay deduplicated across undo, redo, role marks and structural moves', () => {
  const baseline = baselineOf(EQUALS, { 3: 'grand_total' })
  const marked = toggleSubtotalRow(stateOf(EQUALS), 2)
  assert.deepEqual(selectAppendCells(transfer(baseline, marked.config), [1, 1]).map((c) => c.row), [1])
  const undone = undoTableEdit(marked)
  assert.deepEqual(selectAppendCells(transfer(baseline, undone.config), [1, 1]).map((c) => c.row), [1, 2])
  const redone = redoTableEdit(undone)
  const kept = selectAppendCells(transfer(baseline, redone.config), [1, 1, 2])
  assert.deepEqual(kept.map((c) => [c.row, c.col]), [[1, 1], [1, 2]], 'the marked row and the grand total stay out')

  const moved = addRowBoundary(stateOf(EQUALS), 0.2)
  const movedPicks = selectAppendCells(transfer(baseline, moved.config), [1, 1, 2])
  assert.deepEqual(movedPicks.map((c) => [c.row, c.col, c.text]),
    [[2, 1, '100.00'], [2, 2, '100.00'], [3, 1, '100.00'], [3, 2, '40.00']])
  assert.ok(movedPicks.every((c) => c.sourceRef), 'shifted figures keep their printed sources')
  const { session: s, id } = openTape()
  const res = appendCellsToSessionTape(s, id, 'pA0', movedPicks)
  assert.equal(res.addedEntries, 4)
  assert.equal(res.linkedEntries, 4)
})

if (failures) {
  console.error(`Table structure: ${failures} failed, ${passed} passed`)
  process.exit(1)
}
console.log(`Table structure checks passed (${passed})`)
