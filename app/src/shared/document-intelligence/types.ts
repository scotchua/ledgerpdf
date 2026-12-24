/**
 * Shared types for the LedgerPDF Document Intelligence Desktop UI (Milestones 28-31).
 */

export type ThemeMode = 'light' | 'dark' | 'high-contrast';

export type WorkspaceTabId =
  | 'overview'
  | 'ocr'
  | 'tables'
  | 'financial'
  | 'conversion'
  | 'batch'
  | 'separation'
  | 'templates'
  | 'tax'
  | 'history'
  | 'workpapers'
  | 'pipelines'
  | 'reconcile'
  | 'collaboration'
  | 'settings';

export interface WorkspaceTabDef {
  id: WorkspaceTabId;
  label: string;
  shortKey: string;
  description: string;
}

export const WORKSPACE_TABS: readonly WorkspaceTabDef[] = [
  { id: 'overview', label: 'Document Intelligence', shortKey: '1', description: 'Universal analysis, 20-trait classification & IR' },
  { id: 'ocr', label: 'OCR Review', shortKey: '2', description: 'Local OCR, backend selector, suspicious words & corrections' },
  { id: 'tables', label: 'Table Extraction', shortKey: '3', description: 'Direct-manipulation boundaries, merge/split, signs & periods' },
  { id: 'financial', label: 'Financial Intelligence', shortKey: '4', description: 'Exact Decimal checks, DR/CR & discrepancy inspector' },
  { id: 'conversion', label: 'Conversion Hub', shortKey: '5', description: '16-format export, combine-to-PDF & Office round-trip' },
  { id: 'batch', label: 'Batch Dashboard', shortKey: '6', description: 'SQLite-checkpointed queue, crash recovery & progress' },
  { id: 'separation', label: 'Document Separation', shortKey: '7', description: '13 boundary cues, duplicate page check & naming templates' },
  { id: 'templates', label: 'Template Designer', shortKey: '8', description: 'Multi-page anchors, versioning, diff & drift refusal' },
  { id: 'tax', label: 'US Tax Forms', shortKey: '9', description: '19 IRS forms, date-role separation & cross-box validation' },
  { id: 'workpapers', label: 'Evidence & Tapes', shortKey: '-', description: 'Native calculator tapes, reconciliations & open exceptions' },
  { id: 'pipelines', label: 'Accounting Pipelines', shortKey: 'p', description: '8 configurable local accounting automation workflows' },
  { id: 'reconcile', label: 'Period Variance', shortKey: 'v', description: 'Prior-year vs current-year variance & carryforward check' },
  { id: 'collaboration', label: 'Agent Collaboration', shortKey: 'a', description: 'Human-in-the-loop proposals, approval & escalation' },
  { id: 'history', label: 'Extraction History', shortKey: '0', description: 'PII-redacted MCP audit & correction log' },
  { id: 'settings', label: 'Preferences', shortKey: ',', description: 'Theme, OCR backend policy, split width & approved folders' },
] as const;

export interface HighlightBox {
  pageIndex: number;
  box: [number, number, number, number];
  label: string;
  provenance?: string;
}

export interface MergedCellSpan {
  row: number;
  col: number;
  rowSpan: number;
  colSpan: number;
}

export interface TableCorrectionConfig {
  version: 1;
  tableId: string;
  pageIndex: number;
  bbox: [number, number, number, number];
  colBoundaries: number[];
  rowBoundaries: number[];
  headerRowCount: number;
  columnPeriods: Record<number, string>;
  mergedCells: MergedCellSpan[];
  matrix: string[][];
  ocrCandidates?: Record<string, string[]>;
}

export interface WorkspacePreferences {
  theme: ThemeMode;
  navCollapsed: boolean;
  previewWidthPx: number;
  preferredOcrBackend: 'auto' | 'tesseract' | 'macos-vision' | 'onnxruntime' | 'windows-ocr';
}

import type { EditCopyOriginalRequest } from '../edit-copy';

export interface DocumentIntelligenceClient {
  invokeTool: (tool: string, args: Record<string, unknown>, signal?: AbortSignal) => Promise<Record<string, unknown>>;
  renderPagePngDataUrl: (path: string, pageIndex: number) => Promise<string>;
  chooseFile?: () => Promise<{ path: string; name: string } | null>;
  openOriginal?: (request: EditCopyOriginalRequest) => Promise<{ path: string; name: string; pageIndex: number }>;
  chooseSave?: (opts: { suggestedName?: string; format?: string; sourcePath?: string }) => Promise<{ path: string; name: string; exists: boolean } | null>;
  /** Asks for a folder and returns the new, not yet created folder one batch run may write to. */
  chooseOutputFolder?: () => Promise<{ path: string; name: string } | null>;
  revealFile?: (path: string) => Promise<{ ok: boolean; path?: string; error?: string }>;
}
