/**
 * Milestone 30: Interactive Table Correction Pure Reducer.
 *
 * Supports:
 * - Adjusting table bounding box (x0, y0, x1, y1)
 * - Adding, removing, and moving column & row boundaries
 * - Merging adjacent cells (right / down) and splitting merged cells
 * - Designating header rows (`headerRowCount`) and marking subtotal rows
 * - Editing cell values, flipping accounting signs (`($125.00)` <-> `$125.00`),
 *   correcting column accounting periods, and picking OCR alternative candidates
 * - Full multi-step Undo / Redo stack
 * - Saving and reopening table correction configurations
 *
 * Every reducer also keeps `sourceAlignment` (the extracted cell each current
 * cell came from) in step with the matrix, so a native tape transfer can carry
 * printed sources only for cells that are unambiguously the extracted ones.
 * Splits and merges clear the origins they touch; bounds and divider moves mark
 * the geometry as edited.
 *
 * Inserting or removing a row or column divider also remaps everything indexed
 * by row or column: merged spans, marked subtotal rows and the header row
 * count. Spans and rows away from the edit shift with their cells. A span the
 * edit cuts through grows (insert) or shrinks (join) and its cells lose their
 * origins; a span the join only half covers is dropped and its cells lose
 * their origins too, so no stale span ever strips or restores an unrelated
 * cell's source.
 *
 * Column accounting periods and OCR candidates (keyed `row:col`, as
 * InteractiveTableCorrector looks them up) follow the original cells the same
 * way. A split line keeps its period and candidates, since its text stays put,
 * and the new empty line gets none. A join keeps a column period only when
 * both joined columns carried the same one, and drops the candidates of both
 * joined cells, since the joined text is no longer what they were read for.
 * Merging cells drops the candidates the merge covers. Keys that are not
 * canonical, point outside the table, or collide on one cell are dropped
 * rather than guessed, so nothing ever lands on an unrelated cell or column.
 *
 * `sourceAlignment` and `subtotalRows` are internal. They never leave the
 * editor in saved, exported or engine-bound configs.
 *
 * Pure TypeScript with no React or JSX, so node tests can import it directly.
 */

import type { MergedCellSpan, TableCorrectionConfig } from '../../../../shared/document-intelligence/types';
import { cloneAlignment, identityAlignment, type CellOrigin, type TableSourceAlignment } from './table-transfer';

/** A table config plus the editor's internal per-cell origin tracking and subtotal marks. */
export type TrackedTableConfig = TableCorrectionConfig & {
  sourceAlignment?: TableSourceAlignment;
  /** Current row indexes the reviewer marked as subtotals, ascending and unique. */
  subtotalRows?: number[];
};

export interface TableEditorState {
  config: TrackedTableConfig;
  undoStack: TrackedTableConfig[];
  redoStack: TrackedTableConfig[];
}

export function cloneConfig(cfg: TrackedTableConfig): TrackedTableConfig {
  const next: TrackedTableConfig = {
    ...cfg,
    bbox: [...cfg.bbox] as [number, number, number, number],
    colBoundaries: [...cfg.colBoundaries],
    rowBoundaries: [...cfg.rowBoundaries],
    columnPeriods: { ...cfg.columnPeriods },
    mergedCells: cfg.mergedCells.map((m) => ({ ...m })),
    matrix: cfg.matrix.map((row) => [...row]),
    ocrCandidates: cfg.ocrCandidates
      ? Object.fromEntries(Object.entries(cfg.ocrCandidates).map(([k, v]) => [k, [...v]]))
      : undefined,
  };
  if (cfg.sourceAlignment) next.sourceAlignment = cloneAlignment(cfg.sourceAlignment);
  else delete next.sourceAlignment;
  if (Array.isArray(cfg.subtotalRows) && cfg.subtotalRows.length > 0) next.subtotalRows = [...cfg.subtotalRows];
  else delete next.subtotalRows;
  return next;
}

/** The config as saved, exported or handed to the engine: no internal tracking or marks. */
export function toPublicTableConfig(cfg: TrackedTableConfig): TableCorrectionConfig {
  const copy = cloneConfig(cfg);
  delete copy.sourceAlignment;
  delete copy.subtotalRows;
  return copy;
}

/**
 * Apply an origin update only while the tracking still matches the matrix.
 * Tracking that has drifted out of shape is dropped, so no cell is aligned.
 */
function trackOrigins(d: TrackedTableConfig, update: (origins: Array<Array<CellOrigin | null>>) => void): void {
  const alignment = d.sourceAlignment;
  if (!alignment) return;
  const matches = alignment.origins.length === d.matrix.length &&
    alignment.origins.every((row, r) => row.length === d.matrix[r].length);
  if (!matches) {
    delete d.sourceAlignment;
    return;
  }
  update(alignment.origins);
}

function markGeometryEdited(d: TrackedTableConfig): void {
  if (d.sourceAlignment) d.sourceAlignment.geometryEdited = true;
}

// ------------------------------------------------- row / column remapping

type Axis = 'row' | 'col';

function spanStart(m: MergedCellSpan, axis: Axis): number {
  return axis === 'row' ? m.row : m.col;
}

function spanLength(m: MergedCellSpan, axis: Axis): number {
  return axis === 'row' ? m.rowSpan : m.colSpan;
}

function withAxis(m: MergedCellSpan, axis: Axis, start: number, length: number): MergedCellSpan {
  return axis === 'row' ? { ...m, row: start, rowSpan: length } : { ...m, col: start, colSpan: length };
}

/** Clear the origin of every current cell a span covers. Call only when matrix and tracking agree. */
function clearSpanOrigins(d: TrackedTableConfig, span: MergedCellSpan): void {
  trackOrigins(d, (origins) => {
    for (let r = Math.max(0, span.row); r < Math.min(origins.length, span.row + span.rowSpan); r++) {
      for (let c = Math.max(0, span.col); c < Math.min(origins[r].length, span.col + span.colSpan); c++) {
        origins[r][c] = null;
      }
    }
  });
}

/**
 * Line `split` on `axis` was divided in two and the new line inserted at
 * `split + 1`. Spans after it shift; spans containing it grow over the new
 * line and lose their origins. Call after the matrix and tracking are updated.
 */
function remapSpansForInsert(d: TrackedTableConfig, axis: Axis, split: number): void {
  const touched: MergedCellSpan[] = [];
  d.mergedCells = d.mergedCells.map((m) => {
    const start = spanStart(m, axis);
    const length = spanLength(m, axis);
    if (start > split) return withAxis(m, axis, start + 1, length);
    if (start + length - 1 < split) return m;
    const grown = withAxis(m, axis, start, length + 1);
    touched.push(grown);
    return grown;
  });
  touched.forEach((m) => clearSpanOrigins(d, m));
}

/**
 * Lines `join` and `join + 1` on `axis` became one line at `join`. Spans after
 * them shift back; a span covering both shrinks; a span covering only one is
 * ambiguous and dropped. Every span the join touched loses its origins. Call
 * after the matrix and tracking are updated.
 */
function remapSpansForJoin(d: TrackedTableConfig, axis: Axis, join: number): void {
  const cleared: MergedCellSpan[] = [];
  const kept: MergedCellSpan[] = [];
  const mapLine = (i: number) => (i > join ? i - 1 : i);
  for (const m of d.mergedCells) {
    const start = spanStart(m, axis);
    const length = spanLength(m, axis);
    const end = start + length - 1;
    if (start > join + 1) {
      kept.push(withAxis(m, axis, start - 1, length));
    } else if (end < join) {
      kept.push(m);
    } else if (start <= join && end >= join + 1) {
      const shrunk = withAxis(m, axis, start, length - 1);
      cleared.push(shrunk);
      if (shrunk.rowSpan > 1 || shrunk.colSpan > 1) kept.push(shrunk);
    } else {
      const from = mapLine(start);
      cleared.push(withAxis(m, axis, from, mapLine(end) - from + 1));
    }
  }
  d.mergedCells = kept;
  cleared.forEach((m) => clearSpanOrigins(d, m));
}

function writeSubtotalRows(d: TrackedTableConfig, rows: Iterable<number>): void {
  const list = Array.from(new Set(rows))
    .filter((r) => Number.isSafeInteger(r) && r >= 0 && r < d.matrix.length)
    .sort((a, b) => a - b);
  if (list.length > 0) d.subtotalRows = list;
  else delete d.subtotalRows;
}

// ------------------------------------------ periods and OCR candidates

const INDEX_KEY = /^(?:0|[1-9]\d*)$/;

/** A canonical non-negative index key ("0", "12"), or null for anything else. */
function parseIndexKey(key: string): number | null {
  if (!INDEX_KEY.test(key)) return null;
  const n = Number(key);
  return Number.isSafeInteger(n) ? n : null;
}

/** A canonical `row:col` key, exactly as InteractiveTableCorrector builds it, or null. */
function parseCellKey(key: string): { r: number; c: number } | null {
  const parts = key.split(':');
  if (parts.length !== 2) return null;
  const r = parseIndexKey(parts[0]);
  const c = parseIndexKey(parts[1]);
  return r === null || c === null ? null : { r, c };
}

/**
 * Re-key OCR candidates after a structural edit. `rowLengths` describes the
 * matrix before the edit; `move` maps a cell that existed then to where it is
 * now, or null when the cell is gone or its text is no longer the one the
 * candidates were read for. Non-canonical keys, keys outside the old matrix
 * and keys that land on the same cell as another key are dropped.
 */
function remapOcrCandidates(
  d: TrackedTableConfig,
  rowLengths: readonly number[],
  move: (r: number, c: number) => { r: number; c: number } | null,
): void {
  if (!d.ocrCandidates) return;
  const next = new Map<string, string[]>();
  const collided = new Set<string>();
  for (const [key, list] of Object.entries(d.ocrCandidates)) {
    const cell = parseCellKey(key);
    if (!cell || cell.r >= rowLengths.length || cell.c >= rowLengths[cell.r]) continue;
    const to = move(cell.r, cell.c);
    if (!to) continue;
    const target = `${to.r}:${to.c}`;
    if (collided.has(target)) continue;
    if (next.has(target)) {
      next.delete(target);
      collided.add(target);
      continue;
    }
    next.set(target, [...list]);
  }
  d.ocrCandidates = Object.fromEntries(next);
}

/** Valid column periods of the matrix before an edit, by column index. */
function readColumnPeriods(d: TrackedTableConfig, width: number): Map<number, string> {
  const periods = new Map<number, string>();
  for (const [key, period] of Object.entries(d.columnPeriods ?? {})) {
    const c = parseIndexKey(key);
    if (c === null || c >= width) continue;
    periods.set(c, period);
  }
  return periods;
}

/** A new empty column was inserted at `at`: columns from `at` on shift right; the new one has no period. */
function shiftColumnPeriodsForInsert(d: TrackedTableConfig, width: number, at: number): void {
  const next: Record<number, string> = {};
  for (const [c, period] of readColumnPeriods(d, width)) next[c >= at ? c + 1 : c] = period;
  d.columnPeriods = next;
}

/**
 * Columns `left` and `left + 1` became one column at `left`. Columns after them
 * shift left. The joined column keeps a period only when both parts carried
 * the same one; otherwise it is ambiguous and dropped.
 */
function joinColumnPeriods(d: TrackedTableConfig, width: number, left: number): void {
  const periods = readColumnPeriods(d, width);
  const next: Record<number, string> = {};
  for (const [c, period] of periods) {
    if (c < left) next[c] = period;
    else if (c > left + 1) next[c - 1] = period;
  }
  const a = periods.get(left);
  if (a !== undefined && a === periods.get(left + 1)) next[left] = a;
  d.columnPeriods = next;
}

// ---------------------------------------------------------------- reducers

export function createInitialTableEditorState(
  matrix: string[][],
  opts?: Partial<Omit<TableCorrectionConfig, 'version' | 'matrix'>>,
): TableEditorState {
  const rows = Math.max(1, matrix.length);
  const cols = Math.max(1, matrix[0]?.length ?? 1);
  const defaultCols = Array.from({ length: cols + 1 }, (_, i) => Number((0.05 + (0.9 * i) / cols).toFixed(4)));
  const defaultRows = Array.from({ length: rows + 1 }, (_, i) => Number((0.1 + (0.75 * i) / rows).toFixed(4)));
  const config: TableCorrectionConfig = {
    version: 1,
    tableId: opts?.tableId ?? 'tbl-1',
    pageIndex: opts?.pageIndex ?? 0,
    bbox: opts?.bbox ?? [defaultCols[0], defaultRows[0], defaultCols[cols], defaultRows[rows]],
    colBoundaries: opts?.colBoundaries ?? defaultCols,
    rowBoundaries: opts?.rowBoundaries ?? defaultRows,
    headerRowCount: opts?.headerRowCount ?? 1,
    columnPeriods: opts?.columnPeriods ?? {},
    mergedCells: opts?.mergedCells ?? [],
    matrix: matrix.map((r) => [...r]),
    ocrCandidates: opts?.ocrCandidates,
  };
  const tracked: TrackedTableConfig = { ...config, sourceAlignment: identityAlignment(matrix) };
  return { config: tracked, undoStack: [], redoStack: [] };
}

function pushEdit(state: TableEditorState, mutator: (draft: TrackedTableConfig) => void): TableEditorState {
  const next = cloneConfig(state.config);
  mutator(next);
  return {
    config: next,
    undoStack: [...state.undoStack, cloneConfig(state.config)],
    redoStack: [],
  };
}

export function adjustTableBbox(state: TableEditorState, bbox: [number, number, number, number]): TableEditorState {
  const [x0, y0, x1, y1] = bbox;
  if (x1 <= x0 || y1 <= y0) return state;
  return pushEdit(state, (d) => {
    const next: [number, number, number, number] = [
      Math.max(0, Math.min(1, Number(x0.toFixed(4)))),
      Math.max(0, Math.min(1, Number(y0.toFixed(4)))),
      Math.max(0, Math.min(1, Number(x1.toFixed(4)))),
      Math.max(0, Math.min(1, Number(y1.toFixed(4)))),
    ];
    if (next.some((v, i) => v !== d.bbox[i])) markGeometryEdited(d);
    d.bbox = next;
  });
}

export function addColumnBoundary(state: TableEditorState, xPos: number): TableEditorState {
  const clamped = Math.max(0.01, Math.min(0.99, Number(xPos.toFixed(4))));
  return pushEdit(state, (d) => {
    if (d.colBoundaries.some((c) => Math.abs(c - clamped) < 0.005)) return;
    const nextCols = [...d.colBoundaries, clamped].sort((a, b) => a - b);
    const insertIdx = Math.max(0, nextCols.indexOf(clamped) - 1);
    d.colBoundaries = nextCols;
    const width = d.matrix[0]?.length ?? 0;
    const rowLengths = d.matrix.map((row) => row.length);
    // The split column keeps its period and candidates (its text stays put); the new empty one gets none.
    shiftColumnPeriodsForInsert(d, width, Math.min(insertIdx + 1, width));
    remapOcrCandidates(d, rowLengths, (r, c) => ({ r, c: c >= Math.min(insertIdx + 1, rowLengths[r]) ? c + 1 : c }));
    // The split column and the new one have no single printed origin.
    trackOrigins(d, (origins) => {
      origins.forEach((row) => {
        const at = Math.min(insertIdx + 1, row.length);
        row.splice(at, 0, null);
        if (at - 1 >= 0) row[at - 1] = null;
      });
    });
    d.matrix = d.matrix.map((row) => {
      const copy = [...row];
      copy.splice(Math.min(insertIdx + 1, copy.length), 0, '');
      return copy;
    });
    const split = Math.min(insertIdx + 1, width) - 1;
    if (split >= 0) remapSpansForInsert(d, 'col', split);
  });
}

export function removeColumnBoundary(state: TableEditorState, boundaryIdx: number): TableEditorState {
  if (boundaryIdx <= 0 || boundaryIdx >= state.config.colBoundaries.length - 1) return state;
  return pushEdit(state, (d) => {
    d.colBoundaries.splice(boundaryIdx, 1);
    const leftCol = boundaryIdx - 1;
    const width = d.matrix[0]?.length ?? 0;
    const rowLengths = d.matrix.map((row) => row.length);
    // The joined column keeps a period only when both parts agreed; joined cells lose their candidates.
    if (leftCol + 1 < width) joinColumnPeriods(d, width, leftCol);
    remapOcrCandidates(d, rowLengths, (r, c) => {
      if (leftCol + 1 >= rowLengths[r] || c < leftCol) return { r, c };
      if (c > leftCol + 1) return { r, c: c - 1 };
      return null;
    });
    // Two columns joined into one: the joined cells have no single printed origin.
    trackOrigins(d, (origins) => {
      origins.forEach((row) => {
        if (leftCol + 1 < row.length) {
          row[leftCol] = null;
          row.splice(leftCol + 1, 1);
        }
      });
    });
    d.matrix = d.matrix.map((row) => {
      const copy = [...row];
      if (leftCol + 1 < copy.length) {
        copy[leftCol] = [copy[leftCol], copy[leftCol + 1]].filter(Boolean).join(' ').trim();
        copy.splice(leftCol + 1, 1);
      }
      return copy;
    });
    if (leftCol + 1 < width) remapSpansForJoin(d, 'col', leftCol);
  });
}

export function moveColumnBoundary(state: TableEditorState, boundaryIdx: number, newX: number): TableEditorState {
  if (boundaryIdx < 0 || boundaryIdx >= state.config.colBoundaries.length) return state;
  const minX = boundaryIdx > 0 ? state.config.colBoundaries[boundaryIdx - 1] + 0.01 : 0.0;
  const maxX = boundaryIdx < state.config.colBoundaries.length - 1 ? state.config.colBoundaries[boundaryIdx + 1] - 0.01 : 1.0;
  const clamped = Math.max(minX, Math.min(maxX, Number(newX.toFixed(4))));
  return pushEdit(state, (d) => {
    if (d.colBoundaries[boundaryIdx] !== clamped) markGeometryEdited(d);
    d.colBoundaries[boundaryIdx] = clamped;
    d.bbox = [d.colBoundaries[0], d.bbox[1], d.colBoundaries[d.colBoundaries.length - 1], d.bbox[3]];
  });
}

export function addRowBoundary(state: TableEditorState, yPos: number): TableEditorState {
  const clamped = Math.max(0.01, Math.min(0.99, Number(yPos.toFixed(4))));
  return pushEdit(state, (d) => {
    if (d.rowBoundaries.some((r) => Math.abs(r - clamped) < 0.005)) return;
    const nextRows = [...d.rowBoundaries, clamped].sort((a, b) => a - b);
    const insertIdx = Math.max(0, nextRows.indexOf(clamped) - 1);
    d.rowBoundaries = nextRows;
    const colCount = d.matrix[0]?.length ?? 1;
    const at = Math.min(insertIdx + 1, d.matrix.length);
    const split = at - 1;
    // The split row keeps its candidates (its text stays put); rows below shift; the new empty row gets none.
    remapOcrCandidates(d, d.matrix.map((row) => row.length), (r, c) => ({ r: r >= at ? r + 1 : r, c }));
    // The split row and the new one have no single printed origin.
    trackOrigins(d, (origins) => {
      if (at - 1 >= 0 && origins[at - 1]) origins[at - 1] = origins[at - 1].map(() => null);
      origins.splice(at, 0, Array<CellOrigin | null>(colCount).fill(null));
    });
    d.matrix.splice(at, 0, Array(colCount).fill(''));
    if (split < 0) return;
    // Both halves of a split header row stay header rows.
    if (split < d.headerRowCount) d.headerRowCount += 1;
    // Rows below shift down; both halves of a split subtotal row stay subtotals.
    const marked: number[] = [];
    for (const r of d.subtotalRows ?? []) {
      if (r > split) marked.push(r + 1);
      else if (r === split) marked.push(r, r + 1);
      else marked.push(r);
    }
    writeSubtotalRows(d, marked);
    remapSpansForInsert(d, 'row', split);
  });
}

export function removeRowBoundary(state: TableEditorState, boundaryIdx: number): TableEditorState {
  if (boundaryIdx <= 0 || boundaryIdx >= state.config.rowBoundaries.length - 1) return state;
  return pushEdit(state, (d) => {
    d.rowBoundaries.splice(boundaryIdx, 1);
    const topRow = boundaryIdx - 1;
    if (topRow + 1 < d.matrix.length) {
      // Joined cells lose their candidates; rows below shift up.
      remapOcrCandidates(d, d.matrix.map((row) => row.length), (r, c) => {
        if (r < topRow) return { r, c };
        if (r > topRow + 1) return { r: r - 1, c };
        return null;
      });
      // Two rows joined into one: the joined cells have no single printed origin.
      trackOrigins(d, (origins) => {
        origins[topRow] = origins[topRow].map(() => null);
        origins.splice(topRow + 1, 1);
      });
      d.matrix[topRow] = d.matrix[topRow].map((val, c) => [val, d.matrix[topRow + 1][c] || ''].filter(Boolean).join(' ').trim());
      d.matrix.splice(topRow + 1, 1);
      // Two header rows joined are one header row.
      if (topRow + 1 < d.headerRowCount) d.headerRowCount -= 1;
      // Rows below shift up; the joined row is a subtotal if either part was.
      writeSubtotalRows(d, (d.subtotalRows ?? []).map((r) => (r > topRow ? r - 1 : r)));
      remapSpansForJoin(d, 'row', topRow);
    }
  });
}

export function mergeCells(state: TableEditorState, row: number, col: number, rowSpan: number, colSpan: number): TableEditorState {
  if (rowSpan < 1 || colSpan < 1 || (rowSpan === 1 && colSpan === 1)) return state;
  return pushEdit(state, (d) => {
    // Every cell in the span loses its printed origin, including the one that
    // receives the joined text. Splitting the merge later does not restore it.
    trackOrigins(d, (origins) => {
      for (let r = row; r < Math.min(origins.length, row + rowSpan); r++) {
        for (let c = col; c < Math.min(origins[r].length, col + colSpan); c++) {
          origins[r][c] = null;
        }
      }
    });
    // Merged cells hold joined or cleared text, so their candidates no longer apply.
    remapOcrCandidates(d, d.matrix.map((cells) => cells.length), (r, c) =>
      r >= row && r < row + rowSpan && c >= col && c < col + colSpan ? null : { r, c });
    const pieces: string[] = [];
    for (let r = row; r < Math.min(d.matrix.length, row + rowSpan); r++) {
      for (let c = col; c < Math.min(d.matrix[r].length, col + colSpan); c++) {
        if (d.matrix[r][c]) pieces.push(d.matrix[r][c]);
        if (r !== row || c !== col) d.matrix[r][c] = '';
      }
    }
    if (d.matrix[row] && col < d.matrix[row].length) {
      d.matrix[row][col] = pieces.join(' ').trim();
    }
    d.mergedCells = d.mergedCells.filter((m) => !(m.row === row && m.col === col));
    d.mergedCells.push({ row, col, rowSpan, colSpan });
  });
}

export function splitMergedCell(state: TableEditorState, row: number, col: number): TableEditorState {
  return pushEdit(state, (d) => {
    // Splitting never restores a printed origin, including for spans loaded with the table.
    d.mergedCells.filter((m) => m.row === row && m.col === col).forEach((m) => clearSpanOrigins(d, m));
    d.mergedCells = d.mergedCells.filter((m) => !(m.row === row && m.col === col));
  });
}

export function setHeaderRowCount(state: TableEditorState, count: number): TableEditorState {
  const clamped = Math.max(0, Math.min(state.config.matrix.length, count));
  return pushEdit(state, (d) => {
    d.headerRowCount = clamped;
  });
}

/** Mark or unmark one row as a subtotal. Marked rows transfer with the subtotal role. */
export function toggleSubtotalRow(state: TableEditorState, row: number): TableEditorState {
  if (!Number.isSafeInteger(row) || row < 0 || row >= state.config.matrix.length) return state;
  return pushEdit(state, (d) => {
    const marked = new Set(d.subtotalRows ?? []);
    if (marked.has(row)) marked.delete(row);
    else marked.add(row);
    writeSubtotalRows(d, marked);
  });
}

export function isSubtotalRow(config: TrackedTableConfig, row: number): boolean {
  return (config.subtotalRows ?? []).includes(row);
}

export function editCellValue(state: TableEditorState, row: number, col: number, value: string): TableEditorState {
  return pushEdit(state, (d) => {
    if (d.matrix[row] && col < d.matrix[row].length) {
      d.matrix[row][col] = value;
    }
  });
}

export function flipAccountingSign(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return raw;
  // ($125.00) -> $125.00
  if (trimmed.startsWith('(') && trimmed.endsWith(')')) {
    return trimmed.slice(1, -1).trim();
  }
  // -$125.00 or −$125.00 -> $125.00
  if (trimmed.startsWith('-') || trimmed.startsWith('−')) {
    return trimmed.slice(1).trim();
  }
  // $125.00 -> ($125.00)
  return `(${trimmed})`;
}

export function flipCellSign(state: TableEditorState, row: number, col: number): TableEditorState {
  const cur = state.config.matrix[row]?.[col] ?? '';
  return editCellValue(state, row, col, flipAccountingSign(cur));
}

export function setColumnPeriod(state: TableEditorState, col: number, period: string): TableEditorState {
  // A period belongs to a real column; anything else would land on unrelated data after a later edit.
  if (!Number.isSafeInteger(col) || col < 0 || col >= (state.config.matrix[0]?.length ?? 0)) return state;
  return pushEdit(state, (d) => {
    if (!period.trim()) {
      delete d.columnPeriods[col];
    } else {
      d.columnPeriods[col] = period.trim();
    }
  });
}

export function undoTableEdit(state: TableEditorState): TableEditorState {
  if (state.undoStack.length === 0) return state;
  const previous = state.undoStack[state.undoStack.length - 1];
  return {
    config: cloneConfig(previous),
    undoStack: state.undoStack.slice(0, -1),
    redoStack: [...state.redoStack, cloneConfig(state.config)],
  };
}

export function redoTableEdit(state: TableEditorState): TableEditorState {
  if (state.redoStack.length === 0) return state;
  const next = state.redoStack[state.redoStack.length - 1];
  return {
    config: cloneConfig(next),
    undoStack: [...state.undoStack, cloneConfig(state.config)],
    redoStack: state.redoStack.slice(0, -1),
  };
}

export function serializeTableConfig(config: TableCorrectionConfig): string {
  return JSON.stringify(toPublicTableConfig(config), null, 2);
}

/**
 * Reopen a saved config. Origin tracking and subtotal marks are never read
 * from JSON: a reopened config from outside this editor session has no aligned
 * cells, whatever its dimensions.
 */
export function deserializeTableConfig(rawJson: string): TableCorrectionConfig {
  const parsed = JSON.parse(rawJson) as TableCorrectionConfig;
  if (parsed.version !== 1 || !Array.isArray(parsed.matrix) || !Array.isArray(parsed.bbox) || parsed.bbox.length !== 4) {
    throw new Error('Invalid TableCorrectionConfig payload.');
  }
  return toPublicTableConfig(parsed);
}
