/**
 * Milestone 30: Direct-Manipulation Interactive Table Correction UI.
 *
 * The pure reducer (bounds, dividers, merges, header rows, subtotal rows, cell
 * edits, sign flips, column periods, undo / redo, keep / go back and origin
 * tracking) lives in `./table-editor-model`. It is re-exported here for
 * existing callers.
 *
 * Subtotal marks live on the tracked editor config, so they follow undo / redo,
 * Go Back to Kept Version, restored sessions (`initialState`) and every native tape
 * transfer. They are stripped, with origin tracking, from exported
 * configs.
 */

import React, { useLayoutEffect, useRef, useState } from 'react';
import type { MergedCellSpan, TableCorrectionConfig } from '../../../../shared/document-intelligence/types';
import {
  addColumnBoundary,
  addRowBoundary,
  adjustTableBbox,
  cloneConfig,
  createInitialTableEditorState,
  editCellValue,
  flipCellSign,
  mergeCells,
  moveColumnBoundary,
  redoTableEdit,
  removeColumnBoundary,
  removeRowBoundary,
  setColumnPeriod,
  setHeaderRowCount,
  splitMergedCell,
  toggleSubtotalRow,
  toPublicTableConfig,
  undoTableEdit,
  type TableEditorState,
  type TrackedTableConfig,
} from './table-editor-model';

export type { TableEditorState, TrackedTableConfig } from './table-editor-model';
export {
  addColumnBoundary,
  addRowBoundary,
  adjustTableBbox,
  createInitialTableEditorState,
  deserializeTableConfig,
  editCellValue,
  flipAccountingSign,
  flipCellSign,
  isSubtotalRow,
  mergeCells,
  moveColumnBoundary,
  redoTableEdit,
  removeColumnBoundary,
  removeRowBoundary,
  serializeTableConfig,
  setColumnPeriod,
  setHeaderRowCount,
  splitMergedCell,
  toggleSubtotalRow,
  toPublicTableConfig,
  undoTableEdit,
} from './table-editor-model';

export interface InteractiveTableCorrectorProps {
  initialMatrix: string[][];
  /** Restores an editor session (for example after switching tabs); must belong to the same table. */
  initialState?: TableEditorState;
  tableId?: string;
  pageIndex?: number;
  headerRowCount?: number;
  ocrCandidates?: Record<string, string[]>;
  colors: Record<string, string>;
  /** The version the person kept to go back to; the owner holds it so it survives switching tabs. */
  keptVersion?: TrackedTableConfig | null;
  onKeepVersion?: (config: TrackedTableConfig) => void;
  onHighlightBbox?: (bbox: [number, number, number, number], label: string) => void;
  /** `config` is the exact current editor config, including origin tracking and subtotal marks. */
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
  keptVersion = null,
  onKeepVersion,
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
  // A clone of the exact config, so going back restores its origin tracking and subtotal marks too.
  const [kept, setKept] = useState<TrackedTableConfig | null>(keptVersion);
  const [dragColIdx, setDragColIdx] = useState<number | null>(null);
  const onStateChangeRef = useRef(onStateChange);
  onStateChangeRef.current = onStateChange;
  useLayoutEffect(() => {
    onStateChangeRef.current?.(state);
  }, [state]);

  const { config } = state;
  const subtotalRows = new Set(config.subtotalRows ?? []);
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
          aria-pressed={subtotalRows.has(selectedCell.r)}
          disabled={selectedCell.r >= config.matrix.length}
          onClick={() => setState((s) => toggleSubtotalRow(s, selectedCell.r))}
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
            const version = cloneConfig(config);
            setKept(version);
            onKeepVersion?.(version);
          }}
          title="Remembers the table as it is now, until you open another document or extract again."
        >
          Keep This Version
        </button>
        {kept && (
          <button
            type="button"
            style={btn}
            onClick={() =>
              setState((s) => ({
                config: cloneConfig(kept),
                undoStack: [...s.undoStack, cloneConfig(s.config)],
                redoStack: [],
              }))
            }
          >
            Go Back to Kept Version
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
