/**
 * Milestone 30: Direct-Manipulation Interactive Table Correction UI & Pure Reducer.
 *
 * Supports:
 * - Adjusting table bounding box (x0, y0, x1, y1)
 * - Adding, removing, and moving column & row boundaries
 * - Merging adjacent cells (right / down) and splitting merged cells
 * - Designating header rows (`headerRowCount`)
 * - Editing cell values, flipping accounting signs (`($125.00)` <-> `$125.00`),
 *   correcting column accounting periods, and picking OCR alternative candidates
 * - Full multi-step Undo / Redo stack
 * - Saving and reopening table correction configurations
 *
 * Every reducer also keeps `sourceAlignment` (the extracted cell each current
 * cell came from) in step with the matrix, so a native tape transfer can carry
 * printed sources only for cells that are unambiguously the extracted ones.
 * Splits and merges clear the origins they touch; bounds and divider moves mark
 * the geometry as edited. The alignment is internal and never leaves the editor
 * in saved or exported configs.
 */

import React, { useEffect, useRef, useState } from 'react';
import type { MergedCellSpan, TableCorrectionConfig } from '../../../../shared/document-intelligence/types';
import { cloneAlignment, identityAlignment, type CellOrigin, type TableSourceAlignment } from './table-transfer';

/** A table config plus the editor's internal per-cell origin tracking. */
export type TrackedTableConfig = TableCorrectionConfig & { sourceAlignment?: TableSourceAlignment };

export interface TableEditorState {
  config: TrackedTableConfig;
  undoStack: TrackedTableConfig[];
  redoStack: TrackedTableConfig[];
}

function cloneConfig(cfg: TrackedTableConfig): TrackedTableConfig {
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
  return next;
}

/** The config as saved, exported or handed to the engine: no internal origin tracking. */
export function toPublicTableConfig(cfg: TrackedTableConfig): TableCorrectionConfig {
  const copy = cloneConfig(cfg);
  delete copy.sourceAlignment;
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
  });
}

export function removeColumnBoundary(state: TableEditorState, boundaryIdx: number): TableEditorState {
  if (boundaryIdx <= 0 || boundaryIdx >= state.config.colBoundaries.length - 1) return state;
  return pushEdit(state, (d) => {
    d.colBoundaries.splice(boundaryIdx, 1);
    const leftCol = boundaryIdx - 1;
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
    // The split row and the new one have no single printed origin.
    trackOrigins(d, (origins) => {
      if (at - 1 >= 0 && origins[at - 1]) origins[at - 1] = origins[at - 1].map(() => null);
      origins.splice(at, 0, Array<CellOrigin | null>(colCount).fill(null));
    });
    d.matrix.splice(at, 0, Array(colCount).fill(''));
  });
}

export function removeRowBoundary(state: TableEditorState, boundaryIdx: number): TableEditorState {
  if (boundaryIdx <= 0 || boundaryIdx >= state.config.rowBoundaries.length - 1) return state;
  return pushEdit(state, (d) => {
    d.rowBoundaries.splice(boundaryIdx, 1);
    const topRow = boundaryIdx - 1;
    if (topRow + 1 < d.matrix.length) {
      // Two rows joined into one: the joined cells have no single printed origin.
      trackOrigins(d, (origins) => {
        origins[topRow] = origins[topRow].map(() => null);
        origins.splice(topRow + 1, 1);
      });
      d.matrix[topRow] = d.matrix[topRow].map((val, c) => [val, d.matrix[topRow + 1][c] || ''].filter(Boolean).join(' ').trim());
      d.matrix.splice(topRow + 1, 1);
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
    d.mergedCells = d.mergedCells.filter((m) => !(m.row === row && m.col === col));
  });
}

export function setHeaderRowCount(state: TableEditorState, count: number): TableEditorState {
  const clamped = Math.max(0, Math.min(state.config.matrix.length, count));
  return pushEdit(state, (d) => {
    d.headerRowCount = clamped;
  });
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
  if (trimmed.startsWith('-') || trimmed.startsWith('\u2212')) {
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
 * Reopen a saved config. Origin tracking is never read from JSON: a reopened
 * config from outside this editor session has no aligned cells, whatever its
 * dimensions.
 */
export function deserializeTableConfig(rawJson: string): TableCorrectionConfig {
  const parsed = JSON.parse(rawJson) as TableCorrectionConfig;
  if (parsed.version !== 1 || !Array.isArray(parsed.matrix) || !Array.isArray(parsed.bbox) || parsed.bbox.length !== 4) {
    throw new Error('Invalid TableCorrectionConfig payload.');
  }
  return toPublicTableConfig(parsed);
}

export interface InteractiveTableCorrectorProps {
  initialMatrix: string[][];
  /** Restores an editor session (for example after switching tabs); must belong to the same table. */
  initialState?: TableEditorState;
  tableId?: string;
  pageIndex?: number;
  headerRowCount?: number;
  ocrCandidates?: Record<string, string[]>;
  colors: Record<string, string>;
  onSaveConfig?: (config: TableCorrectionConfig) => void;
  onHighlightBbox?: (bbox: [number, number, number, number], label: string) => void;
  /** `config` is the exact current editor config, including origin tracking. */
  onSendColumnToTape?: (colIndex: number, matrix: string[][], config: TrackedTableConfig) => void;
  onExportCorrectedTable?: (config: TableCorrectionConfig) => void;
  /** Reports every editor state change so other actions transfer the same current table. */
  onStateChange?: (state: TableEditorState) => void;
}

export const InteractiveTableCorrector: React.FC<InteractiveTableCorrectorProps> = ({
  initialMatrix,
  initialState,
  tableId = 'tbl-1',
  pageIndex = 0,
  headerRowCount,
  ocrCandidates,
  colors,
  onSaveConfig,
  onHighlightBbox,
  onSendColumnToTape,
  onExportCorrectedTable,
  onStateChange,
}) => {
  const [state, setState] = useState<TableEditorState>(() =>
    initialState ??
    createInitialTableEditorState(initialMatrix, {
      tableId,
      pageIndex,
      ocrCandidates,
      ...(headerRowCount !== undefined ? { headerRowCount } : {}),
    }),
  );
  const [selectedCell, setSelectedCell] = useState<{ r: number; c: number }>({ r: 0, c: 0 });
  const [subtotalRows, setSubtotalRows] = useState<Set<number>>(() => new Set());
  const [savedSnapshot, setSavedSnapshot] = useState<string>('');
  const [dragColIdx, setDragColIdx] = useState<number | null>(null);
  // The exact config captured at Save, so Reopen restores its origin tracking too.
  const savedConfigRef = useRef<TrackedTableConfig | null>(null);
  const onStateChangeRef = useRef(onStateChange);
  onStateChangeRef.current = onStateChange;
  useEffect(() => {
    onStateChangeRef.current?.(state);
  }, [state]);

  const { config } = state;
  const cellKey = `${selectedCell.r}:${selectedCell.c}`;
  const candidates = config.ocrCandidates?.[cellKey] ?? [];
  const activeMerge: MergedCellSpan | undefined = config.mergedCells.find(
    (m) => m.row === selectedCell.r && m.col === selectedCell.c,
  );

  const btn: React.CSSProperties = {
    border: `1px solid ${colors.border}`,
    background: colors.bg,
    color: colors.text,
    borderRadius: 4,
    padding: '4px 8px',
    cursor: 'pointer',
    fontSize: 12,
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !e.shiftKey) {
      e.preventDefault();
      setState(undoTableEdit);
    } else if ((e.ctrlKey || e.metaKey) && (e.key.toLowerCase() === 'y' || (e.key.toLowerCase() === 'z' && e.shiftKey))) {
      e.preventDefault();
      setState(redoTableEdit);
    } else if (e.key === 'ArrowDown' && e.altKey) {
      e.preventDefault();
      setSelectedCell((p) => ({ r: Math.min(config.matrix.length - 1, p.r + 1), c: p.c }));
    } else if (e.key === 'ArrowUp' && e.altKey) {
      e.preventDefault();
      setSelectedCell((p) => ({ r: Math.max(0, p.r - 1), c: p.c }));
    }
  };

  return (
    <div data-testid="interactive-table-corrector" onKeyDown={handleKeyDown} style={{ marginTop: 10 }}>
      {/* Direct Manipulation Controls */}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 8, alignItems: 'center' }}>
        <button type="button" style={btn} disabled={state.undoStack.length === 0} onClick={() => setState(undoTableEdit)}>
          Undo ({state.undoStack.length})
        </button>
        <button type="button" style={btn} disabled={state.redoStack.length === 0} onClick={() => setState(redoTableEdit)}>
          Redo ({state.redoStack.length})
        </button>
        <button
          type="button"
          style={btn}
          onClick={() => {
            const mid = (config.bbox[0] + config.bbox[2]) / 2;
            setState((s) => addColumnBoundary(s, mid));
          }}
        >
          + Split Column
        </button>
        <button
          type="button"
          style={btn}
          disabled={config.colBoundaries.length <= 2}
          onClick={() => setState((s) => removeColumnBoundary(s, Math.max(1, selectedCell.c)))}
        >
          - Remove Col Split
        </button>
        <button
          type="button"
          style={btn}
          onClick={() => {
            const mid = (config.bbox[1] + config.bbox[3]) / 2;
            setState((s) => addRowBoundary(s, mid));
          }}
        >
          + Split Row
        </button>
        <button
          type="button"
          style={btn}
          disabled={config.rowBoundaries.length <= 2}
          onClick={() => setState((s) => removeRowBoundary(s, Math.max(1, selectedCell.r)))}
        >
          - Remove Row Split
        </button>
        <button
          type="button"
          style={btn}
          onClick={() => setState((s) => mergeCells(s, selectedCell.r, selectedCell.c, 1, 2))}
        >
          Merge Right
        </button>
        <button
          type="button"
          style={btn}
          disabled={!activeMerge}
          onClick={() => setState((s) => splitMergedCell(s, selectedCell.r, selectedCell.c))}
        >
          Split Cell
        </button>
        <button
          type="button"
          style={btn}
          onClick={() => setState((s) => flipCellSign(s, selectedCell.r, selectedCell.c))}
        >
          Flip Sign (+/-)
        </button>
        <button
          type="button"
          style={btn}
          onClick={() =>
            setSubtotalRows((prev) => {
              const next = new Set(prev);
              if (next.has(selectedCell.r)) next.delete(selectedCell.r);
              else next.add(selectedCell.r);
              return next;
            })
          }
        >
          {subtotalRows.has(selectedCell.r) ? 'Unmark Subtotal Row' : 'Mark Subtotal Row'}
        </button>
        <label style={{ fontSize: 12 }}>
          Header Rows:{' '}
          <input
            aria-label="Header rows count"
            type="number"
            min={0}
            max={config.matrix.length}
            value={config.headerRowCount}
            onChange={(e) => setState((s) => setHeaderRowCount(s, Number(e.target.value)))}
            style={{ width: 44, padding: 2 }}
          />
        </label>
        <button
          type="button"
          style={{ ...btn, background: colors.accent, color: colors.accentText }}
          onClick={() => {
            savedConfigRef.current = cloneConfig(config);
            setSavedSnapshot(serializeTableConfig(config));
            onSaveConfig?.(toPublicTableConfig(config));
          }}
        >
          Save Config
        </button>
        {savedSnapshot && (
          <button
            type="button"
            style={btn}
            onClick={() =>
              setState((s) => ({
                config: savedConfigRef.current ? cloneConfig(savedConfigRef.current) : deserializeTableConfig(savedSnapshot),
                undoStack: [...s.undoStack, cloneConfig(s.config)],
                redoStack: [],
              }))
            }
          >
            Reopen Saved Config
          </button>
        )}
        {onSendColumnToTape && (
          <button
            type="button"
            style={btn}
            onClick={() => onSendColumnToTape(selectedCell.c, config.matrix.map((row) => [...row]), cloneConfig(config))}
          >
            Send Col {selectedCell.c + 1} to Native Tape
          </button>
        )}
        {onExportCorrectedTable && (
          <button
            type="button"
            style={btn}
            onClick={() => onExportCorrectedTable(toPublicTableConfig(config))}
          >
            Export Corrected Table
          </button>
        )}
      </div>

      {/* Visual Pointer-Draggable Column Divider Track */}
      <div
        data-testid="column-divider-track"
        onPointerMove={(e) => {
          if (dragColIdx === null) return;
          const rect = e.currentTarget.getBoundingClientRect();
          if (rect.width > 0) {
            const normX = Math.max(0.01, Math.min(0.99, (e.clientX - rect.left) / rect.width));
            setState((s) => moveColumnBoundary(s, dragColIdx, normX));
          }
        }}
        onPointerUp={() => setDragColIdx(null)}
        style={{ position: 'relative', height: 22, background: colors.bg, border: `1px solid ${colors.border}`, borderRadius: 4, marginBottom: 8 }}
      >
        {config.colBoundaries.map((xPos, idx) => (
          <div
            key={idx}
            role="slider"
            tabIndex={0}
            aria-label={`Column divider ${idx}`}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(xPos * 100)}
            onPointerDown={() => setDragColIdx(idx)}
            onKeyDown={(e) => {
              if (e.key === 'ArrowRight') {
                e.preventDefault();
                setState((s) => moveColumnBoundary(s, idx, xPos + 0.02));
              } else if (e.key === 'ArrowLeft') {
                e.preventDefault();
                setState((s) => moveColumnBoundary(s, idx, xPos - 0.02));
              }
            }}
            style={{
              position: 'absolute',
              left: `${xPos * 100}%`,
              top: 0,
              bottom: 0,
              width: 8,
              transform: 'translateX(-4px)',
              background: dragColIdx === idx ? colors.accent : colors.muted,
              cursor: 'ew-resize',
            }}
          />
        ))}
      </div>

      {/* Bounding Box Adjuster */}
      <div style={{ display: 'flex', gap: 8, fontSize: 11, marginBottom: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <strong>Table Bounds:</strong>
        {(['x0', 'y0', 'x1', 'y1'] as const).map((axis, idx) => (
          <label key={axis}>
            {axis}:{' '}
            <input
              aria-label={`Table bound ${axis}`}
              type="number"
              step={0.01}
              min={0}
              max={1}
              value={config.bbox[idx]}
              onChange={(e) => {
                const next = [...config.bbox] as [number, number, number, number];
                next[idx] = Number(e.target.value);
                setState((s) => adjustTableBbox(s, next));
                onHighlightBbox?.(next, `Table ${config.tableId} Bounds`);
              }}
              style={{ width: 56, padding: 2 }}
            />
          </label>
        ))}
      </div>

      {/* OCR Alternative Candidates for Selected Cell */}
      {candidates.length > 0 && (
        <div style={{ marginBottom: 8, fontSize: 12 }}>
          <strong>OCR Candidates (R{selectedCell.r + 1}C{selectedCell.c + 1}):</strong>{' '}
          {candidates.map((cand) => (
            <button
              key={cand}
              type="button"
              style={{ ...btn, marginLeft: 4 }}
              onClick={() => setState((s) => editCellValue(s, selectedCell.r, selectedCell.c, cand))}
            >
              {cand}
            </button>
          ))}
        </div>
      )}

      {/* Editable Grid with Accounting Period Column Headers */}
      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
          <thead>
            <tr>
              {(config.matrix[0] ?? []).map((_, ci) => (
                <th key={ci} style={{ border: `1px solid ${colors.border}`, padding: 3, background: colors.bg }}>
                  <input
                    aria-label={`Column ${ci + 1} accounting period`}
                    placeholder={`Period Col ${ci + 1}`}
                    value={config.columnPeriods[ci] ?? ''}
                    onChange={(e) => setState((s) => setColumnPeriod(s, ci, e.target.value))}
                    style={{ width: '100%', border: 'none', background: 'transparent', color: colors.muted, fontSize: 11 }}
                  />
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {config.matrix.map((row, ri) => (
              <tr
                key={ri}
                data-subtotal-row={subtotalRows.has(ri) ? 'true' : 'false'}
                style={{
                  background: ri < config.headerRowCount || subtotalRows.has(ri) ? colors.bg : 'transparent',
                  fontWeight: ri < config.headerRowCount || subtotalRows.has(ri) ? 700 : 400,
                }}
              >
                {row.map((cell, ci) => {
                  const isSel = selectedCell.r === ri && selectedCell.c === ci;
                  return (
                    <td
                      key={ci}
                      style={{
                        border: `1px solid ${isSel ? colors.accent : colors.border}`,
                        padding: 3,
                      }}
                    >
                      <input
                        aria-label={`Row ${ri + 1} Column ${ci + 1}`}
                        value={cell}
                        onFocus={() => setSelectedCell({ r: ri, c: ci })}
                        onChange={(e) => setState((s) => editCellValue(s, ri, ci, e.target.value))}
                        style={{ width: '100%', border: 'none', background: 'transparent', color: colors.text, fontSize: 12 }}
                      />
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
};

export default InteractiveTableCorrector;
