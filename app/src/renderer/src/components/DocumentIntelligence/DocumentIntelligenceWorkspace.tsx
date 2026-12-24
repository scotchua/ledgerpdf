/**
 * Milestones 28-31: Production LedgerPDF Document Intelligence Desktop Workspace.
 *
 * Embeddable React + TypeScript workspace integrating all 15 accounting & PDF workflows:
 * - Light, Dark, and WCAG AAA High-Contrast themes with persistent preferences
 * - Collapsible navigation rail & resizable side-by-side PDF preview split
 * - Progress indicator & Cancel (AbortController) for long-running operations
 * - Direct-manipulation InteractiveTableCorrector (M30)
 * - Native LedgerPDF Calculator Tape & Open Exception guard bridge (M31)
 * - Full keyboard navigation, ARIA tablist/tabpanel landmarks, live announcements & focus restoration
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  WORKSPACE_TABS,
  type DocumentIntelligenceClient,
  type HighlightBox,
  type TableCorrectionConfig,
  type ThemeMode,
  type WorkspacePreferences,
  type WorkspaceTabId,
} from '../../../../shared/document-intelligence/types';
import type { CorrectedTableArgs } from '../../../../shared/document-intelligence/mcp-contracts';
import { formatDocIntelError } from '../../../../shared/document-intelligence/error-messages';
import type { BinderPageOriginal } from '../../edit-copy-original';
import {
  InteractiveTableCorrector,
  createInitialTableEditorState,
  type TableEditorState,
  type TrackedTableConfig,
} from './InteractiveTableCorrector';
import {
  baselineFromExtractedTable,
  buildTapeCellsFromTable,
  selectAppendCells,
  tableDiffersFromExtraction,
  type ExtractedTableBaseline,
  type TableTransferResult,
} from './table-transfer';

import type { ExtractedCellInput } from './tape-bridge';
import { parseTapeColumnsDraft } from './tape-column-selection';

export interface NativeBinderTapeSummary {
  id: string;
  title: string;
  pageId: string;
  entryCount: number;
  footingExpectedCents?: number;
  openExceptionCount: number;
}

export interface DocumentIntelligenceWorkspaceProps {
  client: DocumentIntelligenceClient;
  binderPage?: BinderPageOriginal | null;
  initialFilePath?: string;
  initialTab?: WorkspaceTabId;
  initialTheme?: ThemeMode;
  availableDemoFiles?: Array<{ label: string; path: string }>;
  onClose?: () => void;
  nativeTapes?: readonly NativeBinderTapeSummary[];
  activeBinderPageId?: string | null;
  onCreateNativeTape?: (params: {
    title: string;
    cells: readonly ExtractedCellInput[];
    selectedCols: number[];
    labelCol?: number;
  }) => { ok: boolean; tapeId?: string; addedEntries?: number; message: string };
  onAppendNativeTape?: (params: {
    tapeId: string;
    cells: readonly ExtractedCellInput[];
  }) => { ok: boolean; addedEntries?: number; message: string };
  onJumpToNativeTape?: (tapeId: string) => void;
}

const PREFS_STORAGE_KEY = 'ledgerpdf.docintel.prefs.v1';

const DEFAULT_PREFS: WorkspacePreferences = {
  theme: 'light',
  navCollapsed: false,
  previewWidthPx: 380,
  preferredOcrBackend: 'auto',
};

function loadPreferences(fallbackTheme: ThemeMode): WorkspacePreferences {
  if (typeof window === 'undefined' || !window.localStorage) {
    return { ...DEFAULT_PREFS, theme: fallbackTheme };
  }
  try {
    const raw = window.localStorage.getItem(PREFS_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_PREFS, theme: fallbackTheme };
    return { ...DEFAULT_PREFS, ...JSON.parse(raw) };
  } catch {
    return { ...DEFAULT_PREFS, theme: fallbackTheme };
  }
}

/** One plain line for each file in a batch. */
function batchItemText(item: any): string {
  const name = String(item?.fileName || 'File');
  if (item?.status === 'failed') return `${name}: ${formatDocIntelError(item.error, 'This file could not be processed.')}`;
  if (item?.status === 'cancelled') return `${name}: canceled`;
  const r = item?.result?.cached ?? item?.result ?? {};
  const count = (n: unknown, one: string, many: string): string[] =>
    typeof n === 'number' ? [`${n} ${n === 1 ? one : many}`] : [];
  const parts = [
    ...count(r.tableCount, 'table', 'tables'),
    ...count(r.discrepancyCount, 'difference to check', 'differences to check'),
    ...count(r.groupCount, 'document', 'documents'),
  ];
  return `${name}: done${parts.length ? `, ${parts.join(', ')}` : ''}`;
}

const THEME_TOKENS: Record<ThemeMode, Record<string, string>> = {
  light: {
    bg: '#f8fafc',
    surface: '#ffffff',
    border: '#cbd5e1',
    text: '#0f172a',
    muted: '#475569',
    accent: '#1d4ed8',
    accentText: '#ffffff',
    danger: '#b91c1c',
    warn: '#b45309',
    ok: '#15803d',
  },
  dark: {
    bg: '#0f172a',
    surface: '#1e293b',
    border: '#334155',
    text: '#f8fafc',
    muted: '#94a3b8',
    accent: '#3b82f6',
    accentText: '#ffffff',
    danger: '#f87171',
    warn: '#fbbf24',
    ok: '#4ade80',
  },
  'high-contrast': {
    bg: '#000000',
    surface: '#0a0a0a',
    border: '#ffffff',
    text: '#ffffff',
    muted: '#ffff00',
    accent: '#00ffff',
    accentText: '#000000',
    danger: '#ff4d4d',
    warn: '#ffff00',
    ok: '#00ff66',
  },
};

export const DocumentIntelligenceWorkspace: React.FC<DocumentIntelligenceWorkspaceProps> = ({
  client,
  binderPage = null,
  initialFilePath = '',
  initialTab = 'overview',
  initialTheme = 'light',
  availableDemoFiles = [],
  onClose,
  nativeTapes = [],
  activeBinderPageId = null,
  onCreateNativeTape,
  onAppendNativeTape,
  onJumpToNativeTape,
}) => {
  const [prefs, setPrefs] = useState<WorkspacePreferences>(() => loadPreferences(initialTheme));
  const [activeTab, setActiveTab] = useState<WorkspaceTabId>(initialTab);
  const [filePath, setFilePath] = useState<string>(initialFilePath);
  const [pageIndex, setPageIndex] = useState<number>(0);
  const [zoom, setZoom] = useState<number>(1.0);
  const [pagePng, setPagePng] = useState<string>('');
  const [highlight, setHighlight] = useState<HighlightBox | null>(null);
  const [busy, setBusy] = useState<boolean>(false);
  const [progressPct, setProgressPct] = useState<number>(0);
  const [statusMessage, setStatusMessage] = useState<string>('Ready — 100% local offline processing');
  const [sourceNotice, setSourceNotice] = useState<string>('');
  const [pendingTableConfigSave, setPendingTableConfigSave] = useState<{
    path: string;
    outputPath: string;
    config: TableCorrectionConfig;
    confirmToken: string;
  } | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const lastFocusedRef = useRef<HTMLElement | null>(null);
  const choiceSeqRef = useRef<number>(0);
  const initialBinderPageRef = useRef<BinderPageOriginal | null>(binderPage);
  const clientRef = useRef<DocumentIntelligenceClient>(client);
  clientRef.current = client;

  // Workspace data states
  const [analysis, setAnalysis] = useState<any>(null);
  const [ocrData, setOcrData] = useState<any>(null);
  // Raw extraction payload, kept only for the current document. Tape transfers
  // never read it; they read `tableBaseline` plus the editor's current state.
  const [, setTablesData] = useState<any>(null);
  const [financialData, setFinancialData] = useState<any>(null);
  const [taxData, setTaxData] = useState<any>(null);
  const [separationData, setSeparationData] = useState<any>(null);
  const [workpaperData, setWorkpaperData] = useState<any>(null);
  const [ocrQuality, setOcrQuality] = useState<any>(null);
  /** The last tool and how it ended, for checks that drive this screen. */
  const [toolState, setToolState] = useState<string>('');
  const [batchData, setBatchData] = useState<any>(null);
  const [batchNotice, setBatchNotice] = useState<{ text: string; error: boolean } | null>(null);
  // DI-002 Export lifecycle state (explicit destination, consistent overwrite, stale-preview invalidation)
  const [conversionOut, setConversionOut] = useState<any>(null);
  const [exportFormat, setExportFormat] = useState<string>('xlsx');
  // B26 What the Excel export holds: the whole document read again from the PDF, or the table as corrected on screen.
  const [exportSource, setExportSource] = useState<'document' | 'table'>('document');
  const [excelProfile, setExcelProfile] = useState<string>('editable_accounting');
  const [exportDestPath, setExportDestPath] = useState<string>('');
  const [exportDestExists, setExportDestExists] = useState<boolean>(false);
  const [exportOverwrite, setExportOverwrite] = useState<boolean>(false);
  const [exportError, setExportError] = useState<string>('');
  const [lastExportedPath, setLastExportedPath] = useState<string>('');
  // DI-006 Native tape selection state
  // Raw CSV draft exactly as typed; parsed on render by parseTapeColumnsDraft.
  const [tapeSelectedColsDraft, setTapeSelectedColsDraft] = useState<string>('1');
  const [appendTapeId, setAppendTapeId] = useState<string>('');
  const [transferNotice, setTransferNotice] = useState<{ text: string; error: boolean } | null>(null);
  const [ocrEditWordId, setOcrEditWordId] = useState<string>('');
  const [ocrEditText, setOcrEditText] = useState<string>('');
  const [editableMatrix, setEditableMatrix] = useState<string[][]>([]);
  const [savedTableCfgMsg, setSavedTableCfgMsg] = useState<string>('');
  // DI-006 The one table every native tape transfer reads: the extraction it was
  // loaded from (bound to file and binder page) and the editor's current state.
  const [tableBaseline, setTableBaseline] = useState<ExtractedTableBaseline | null>(null);
  const [tableEditor, setTableEditor] = useState<{ key: string; state: TableEditorState } | null>(null);
  const extractionSeqRef = useRef<number>(0);
  const filePathRef = useRef<string>(filePath);
  filePathRef.current = filePath;
  const binderPageRef = useRef<string | null>(activeBinderPageId);
  binderPageRef.current = activeBinderPageId;

  const theme = prefs.theme;
  const colors = THEME_TOKENS[theme];

  /** Drop every table loaded for a previous document or binder page. */
  const clearLoadedTable = useCallback((notice?: string) => {
    extractionSeqRef.current += 1;
    setTablesData(null);
    setTableBaseline(null);
    setTableEditor(null);
    setEditableMatrix([]);
    setSavedTableCfgMsg('');
    setWorkpaperData(null);
    setExportSource('document');
    setConversionOut(null);
    setTransferNotice(notice ? { text: notice, error: false } : null);
  }, []);

  const switchDocument = useCallback((nextPath: string, nextPageIndex = 0) => {
    setFilePath(nextPath);
    setPageIndex(nextPageIndex);
    setHighlight(null);
    setOcrQuality(null);
    setBatchData(null);
    setBatchNotice(null);
    setConversionOut(null);
    setExportDestPath('');
    setExportDestExists(false);
    setExportError('');
    setPendingTableConfigSave(null);
    clearLoadedTable();
  }, [clearLoadedTable]);

  useEffect(() => {
    const initial = initialBinderPageRef.current;
    if (!initial) return;
    if (!initial.available) {
      setSourceNotice(initial.reason);
      setStatusMessage(initial.reason);
      return;
    }
    const openOriginal = clientRef.current.openOriginal;
    if (!openOriginal) return;
    const seq = ++choiceSeqRef.current;
    setSourceNotice('');
    setStatusMessage(`Opening ${initial.name}…`);
    void (async () => {
      try {
        const opened = await openOriginal(initial.request);
        if (seq !== choiceSeqRef.current) return;
        switchDocument(opened.path, opened.pageIndex);
        setStatusMessage(`Loaded ${opened.name} (page ${opened.pageIndex + 1})`);
      } catch (err) {
        if (seq !== choiceSeqRef.current) return;
        const plain = formatDocIntelError(err);
        setSourceNotice(plain);
        setStatusMessage(plain);
      }
    })();
    return () => {
      choiceSeqRef.current += 1;
    };
  }, [switchDocument]);

  // A table extracted while another binder page was active is never reused.
  useEffect(() => {
    if (tableBaseline && tableBaseline.binderPageId !== activeBinderPageId) {
      clearLoadedTable('The binder page changed, so the extracted table was cleared. Extract tables again for this page.');
    }
  }, [activeBinderPageId, tableBaseline, clearLoadedTable]);

  const notifyTransfer = (text: string, error: boolean) => {
    setTransferNotice({ text, error });
    setStatusMessage(text);
  };

  /** The current table as the editor holds it, or the untouched extraction if the editor has not reported yet. */
  const currentTableConfig = (override?: TrackedTableConfig): TrackedTableConfig | null => {
    if (!tableBaseline) return null;
    if (override) return override;
    if (tableEditor && tableEditor.key === tableBaseline.key) return tableEditor.state.config;
    return createInitialTableEditorState(tableBaseline.matrix, {
      tableId: tableBaseline.tableId,
      pageIndex: tableBaseline.pageIndex,
      headerRowCount: tableBaseline.headerRowCount,
    }).config;
  };

  /** The table on screen, bound to the document it was read from. Null when there is nothing real to export. */
  const tableForExport = (): CorrectedTableArgs | null => {
    if (!tableBaseline || tableBaseline.filePath !== filePath || tableBaseline.binderPageId !== activeBinderPageId) return null;
    const config = currentTableConfig();
    if (!config) return null;
    return {
      matrix: config.matrix,
      header_row_count: config.headerRowCount,
      subtotal_rows: config.subtotalRows ?? [],
      column_periods: { ...config.columnPeriods },
      page_index: tableBaseline.pageIndex,
    };
  };

  const chooseExportSource = (next: 'document' | 'table') => {
    setExportSource(next);
    if (next === 'table') setExportFormat('xlsx');
    setExportDestPath('');
    setExportDestExists(false);
    setExportOverwrite(false);
    setConversionOut(null);
    setExportError('');
    setLastExportedPath('');
  };

  /** Shared by Tables Send and Workpapers Create / Append: same table, same conversion. */
  const convertCurrentTable = (override?: TrackedTableConfig): TableTransferResult => {
    if (!tableBaseline) {
      return buildTapeCellsFromTable(null, { matrix: [], headerRowCount: 0 });
    }
    if (tableBaseline.filePath !== filePath || tableBaseline.binderPageId !== activeBinderPageId) {
      return {
        ok: false,
        error: 'The loaded table was extracted for a different document or binder page. Extract tables again before sending figures to a native tape.',
      };
    }
    const config = currentTableConfig(override);
    if (!config) return buildTapeCellsFromTable(null, { matrix: [], headerRowCount: 0 });
    return buildTapeCellsFromTable(tableBaseline, config);
  };

  const createNativeTapeFromCurrentTable = (selectedCols: number[], title: string, override?: TrackedTableConfig) => {
    if (!onCreateNativeTape || !activeBinderPageId) return false;
    const transfer = convertCurrentTable(override);
    if (!transfer.ok) {
      notifyTransfer(transfer.error, true);
      return true;
    }
    const res = onCreateNativeTape({ title, cells: transfer.cells, selectedCols, labelCol: 0 });
    notifyTransfer([res.message, ...(res.ok ? transfer.notes : [])].join(' '), !res.ok);
    return true;
  };

  const updatePrefs = useCallback((patch: Partial<WorkspacePreferences>) => {
    setPrefs((prev) => {
      const next = { ...prev, ...patch };
      if (typeof window !== 'undefined' && window.localStorage) {
        try {
          window.localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify(next));
        } catch {
          // ignore storage quota failures
        }
      }
      return next;
    });
  }, []);

  const loadPreview = useCallback(
    async (targetPath: string, pIdx: number) => {
      if (!targetPath) return;
      try {
        const dataUrl = await client.renderPagePngDataUrl(targetPath, pIdx);
        setPagePng(dataUrl);
      } catch {
        setPagePng('');
      }
    },
    [client],
  );

  useEffect(() => {
    if (filePath) {
      void loadPreview(filePath, pageIndex);
    }
  }, [filePath, pageIndex, loadPreview]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.altKey) {
        const match = WORKSPACE_TABS.find((t) => t.shortKey === e.key.toLowerCase());
        if (match) {
          e.preventDefault();
          setActiveTab(match.id);
        }
      } else if (e.key === 'Escape') {
        setHighlight(null);
        lastFocusedRef.current?.focus();
      } else if ((e.ctrlKey || e.metaKey) && (e.key === '=' || e.key === '+')) {
        e.preventDefault();
        setZoom((z) => Math.min(2.5, Number((z + 0.15).toFixed(2))));
      } else if ((e.ctrlKey || e.metaKey) && e.key === '-') {
        e.preventDefault();
        setZoom((z) => Math.max(0.5, Number((z - 0.15).toFixed(2))));
      }
    };
    if (typeof window !== 'undefined') {
      window.addEventListener('keydown', onKeyDown);
      return () => window.removeEventListener('keydown', onKeyDown);
    }
    return undefined;
  }, []);

  const cancelRunning = () => {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
      setBusy(false);
      setProgressPct(0);
      setStatusMessage('Cancelled local operation.');
    }
  };

  const runTool = async (
    tool: string,
    args: Record<string, unknown>,
    onSuccess: (res: any) => void,
    onError?: (plainMessage: string) => void,
  ) => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setBusy(true);
    setProgressPct(25);
    setStatusMessage('Working…');
    setToolState(`${tool}:running`);
    try {
      const env: any = await client.invokeTool(tool, args, ctrl.signal);
      if (ctrl.signal.aborted) return;
      setProgressPct(100);
      if (!env?.ok) {
        const plain = formatDocIntelError(env?.error);
        setStatusMessage(plain);
        setToolState(`${tool}:failed`);
        onError?.(plain);
      } else {
        setStatusMessage('Done.');
        setToolState(`${tool}:done`);
        onSuccess(env.result);
      }
    } catch (err: unknown) {
      if (!ctrl.signal.aborted) {
        const plain = formatDocIntelError(err);
        setStatusMessage(plain);
        setToolState(`${tool}:failed`);
        onError?.(plain);
      }
    } finally {
      if (abortRef.current === ctrl) {
        abortRef.current = null;
        setBusy(false);
      }
    }
  };

  /** B27 A batch run writes only where the person just chose. Cancelling writes nothing. */
  const runBatch = async (recipe: 'accounting' | 'tax_organizer') => {
    if (!client.chooseOutputFolder || !filePath) return;
    const requestedPath = filePath;
    setBatchNotice(null);
    setBatchData(null);
    try {
      const folder = await client.chooseOutputFolder();
      if (!folder) {
        setBatchNotice({ text: 'Canceled. No batch files were written.', error: false });
        return;
      }
      if (filePathRef.current !== requestedPath) {
        setBatchNotice({ text: 'The document changed while you were choosing a folder. Run the batch again.', error: true });
        return;
      }
      await runTool(
        'document_batch_submit',
        { paths: [requestedPath], recipe, output_dir: folder.path },
        (res) => {
          setBatchData(res);
          const failed = (res?.summary?.items || []).filter((item: any) => item.status === 'failed').length;
          setBatchNotice(
            failed
              ? { text: `${failed} ${failed === 1 ? 'file' : 'files'} could not be processed. Anything written is in ${folder.path}`, error: true }
              : { text: `Batch files are in ${folder.path}`, error: false },
          );
        },
        (plain) => setBatchNotice({ text: plain, error: true }),
      );
    } catch (err) {
      setBatchNotice({ text: formatDocIntelError(err), error: true });
    }
  };

  const focusSourceRef = (sr: any, label: string) => {
    if (!sr || !Array.isArray(sr.box)) return;
    if (typeof document !== 'undefined' && document.activeElement instanceof HTMLElement) {
      lastFocusedRef.current = document.activeElement;
    }
    setPageIndex(sr.pageIndex ?? 0);
    setHighlight({
      pageIndex: sr.pageIndex ?? 0,
      box: sr.box as [number, number, number, number],
      label,
      provenance: sr.provenance,
    });
  };

  const panelStyle: React.CSSProperties = {
    background: colors.surface,
    border: `1px solid ${colors.border}`,
    borderRadius: 8,
    padding: 14,
  };

  const btnStyle: React.CSSProperties = {
    background: colors.accent,
    color: colors.accentText,
    border: `1px solid ${colors.border}`,
    borderRadius: 6,
    padding: '6px 12px',
    cursor: 'pointer',
    fontWeight: 600,
    fontSize: 13,
  };

  const handleSaveTableConfig = async (cfg: TableCorrectionConfig) => {
    setPendingTableConfigSave(null);
    if (!filePath) {
      setSavedTableCfgMsg('Choose a document first before saving a table configuration.');
      return;
    }
    if (!client.chooseSave) {
      setSavedTableCfgMsg('Choose a save destination in the desktop app to save a table configuration.');
      return;
    }
    try {
      const base = filePath.replace(/\.[^./\\]+$/, '');
      const suggestedName = `${base.split(/[\\/]/).pop() || 'table'}.table_config.json`;
      const picked = await client.chooseSave({
        suggestedName,
        format: 'json',
        sourcePath: filePath,
      });
      if (!picked) {
        setSavedTableCfgMsg('Save canceled. No table configuration was written.');
        return;
      }
      const targetPath = picked.path;
      const sourceForSave = filePath;
      void runTool(
        'document_tables_save_config',
        { path: sourceForSave, output_path: targetPath, config: cfg, preview_only: true },
        (res) => {
          const token = typeof res?.confirmToken === 'string' ? res.confirmToken : '';
          const planned = typeof res?.plannedOutput === 'string' ? res.plannedOutput : targetPath;
          if (token) {
            setPendingTableConfigSave({ path: sourceForSave, outputPath: planned, config: cfg, confirmToken: token });
            setSavedTableCfgMsg(`Ready to save table configuration for ${cfg.tableId} to ${picked.name}. Confirm to write the file.`);
          } else {
            setSavedTableCfgMsg(`Preview issued to save config for ${cfg.tableId}.`);
          }
        },
        (plain) => setSavedTableCfgMsg(plain),
      );
    } catch (err) {
      const plain = formatDocIntelError(err);
      setSavedTableCfgMsg(plain);
      setStatusMessage(plain);
    }
  };

  const confirmSaveTableConfig = () => {
    if (!pendingTableConfigSave) return;
    const { path: sourceForSave, outputPath, config, confirmToken } = pendingTableConfigSave;
    void runTool(
      'document_tables_save_config',
      { path: sourceForSave, output_path: outputPath, config, confirm_token: confirmToken },
      () => {
        setPendingTableConfigSave(null);
        setSavedTableCfgMsg(`Saved table configuration to ${outputPath.split(/[\\/]/).pop() || outputPath}.`);
      },
      (plain) => setSavedTableCfgMsg(plain),
    );
  };

  const renderActiveWorkspace = () => {
    switch (activeTab) {
      case 'overview':
        return (
          <div style={panelStyle} data-workspace="overview" role="tabpanel">
            <h3>Document Intelligence Overview</h3>
            <p style={{ color: colors.muted, fontSize: 13 }}>
              Analyzes PDFs into the versioned, iPad-portable Intermediate Document Model (20 page traits, zero cloud calls).
            </p>
            <button style={btnStyle} disabled={busy || !filePath} onClick={() => void runTool('document_analyze', { path: filePath }, setAnalysis)}>
              Analyze Document
            </button>
            {analysis && (
              <div style={{ marginTop: 12, fontSize: 13 }}>
                <div><strong>Document Kind:</strong> {analysis.documentKind}</div>
                <div><strong>Pages:</strong> {analysis.pageCount}</div>
                <div><strong>SHA-256:</strong> <code>{String(analysis.fileSha256 || '').slice(0, 24)}...</code></div>
                <div><strong>Categories:</strong> {(analysis.primaryCategories || []).join(', ') || 'None'}</div>
              </div>
            )}
          </div>
        );

      case 'ocr':
        return (
          <div style={panelStyle} data-workspace="ocr" role="tabpanel">
            <h3>Local OCR Review & Backend Policy</h3>
            <p style={{ fontSize: 12, color: colors.muted }}>
              Active backend policy: <strong>{prefs.preferredOcrBackend}</strong> (strict error on unavailable backend — zero silent fallback).
            </p>
            <div style={{ display: 'flex', gap: 8, marginBottom: 10 }}>
              <button
                style={btnStyle}
                disabled={busy || !filePath}
                onClick={() => void runTool('document_ocr_run', { path: filePath, backend: prefs.preferredOcrBackend }, setOcrData)}
              >
                Run Local OCR
              </button>
              <button style={btnStyle} disabled={busy || !filePath} onClick={() => void runTool('document_ocr_quality_report', { path: filePath }, setOcrQuality)}>
                OCR Quality Audit
              </button>
            </div>
            {Array.isArray(ocrQuality?.quality) && (
              <div data-testid="ocr-quality" style={{ fontSize: 12, marginBottom: 10 }}>
                <strong>Quality of the recognized text</strong>
                <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                  {ocrQuality.quality.map((q: any) => (
                    <li key={q.pageNumber}>
                      Page {q.pageNumber}: average confidence {q.averageConfidence}%, {q.suspiciousWordCount}{' '}
                      {q.suspiciousWordCount === 1 ? 'word' : 'words'} to check, {q.unrecognizedRegionCount}{' '}
                      {q.unrecognizedRegionCount === 1 ? 'area' : 'areas'} not read
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {ocrData?.pages?.items && (
              <div style={{ maxHeight: 260, overflowY: 'auto', fontSize: 12 }}>
                {ocrData.pages.items.map((pg: any) => (
                  <div key={pg.pageIndex} style={{ marginBottom: 8 }}>
                    <strong>Page {pg.pageNumber}</strong> (Avg Conf: {pg.averageConfidence}%)
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 4 }}>
                      {(pg.words || []).slice(0, 60).map((w: any) => (
                        <button
                          key={w.wordId}
                          type="button"
                          onClick={() => {
                            focusSourceRef(w.sourceRef, `${w.text} (${w.confidence}%)`);
                            setOcrEditWordId(w.wordId);
                            setOcrEditText(w.text);
                          }}
                          style={{
                            border: `1px solid ${w.suspicious ? colors.warn : colors.border}`,
                            background: colors.bg,
                            color: colors.text,
                            borderRadius: 4,
                            padding: '2px 5px',
                            cursor: 'pointer',
                            fontSize: 11,
                          }}
                        >
                          {w.text}
                        </button>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            )}
            {ocrEditWordId && (
              <div style={{ marginTop: 10, display: 'flex', gap: 8, alignItems: 'center' }}>
                <input
                  aria-label="OCR corrected word"
                  value={ocrEditText}
                  onChange={(e) => setOcrEditText(e.target.value)}
                  style={{ padding: 5, borderRadius: 4, border: `1px solid ${colors.border}`, background: colors.bg, color: colors.text }}
                />
                <button
                  style={btnStyle}
                  onClick={() =>
                    void runTool(
                      'document_ocr_correct_word',
                      { path: filePath, page_index: pageIndex, word_id: ocrEditWordId, original_text: '', corrected_text: ocrEditText },
                      () => setStatusMessage(`Saved reversible OCR correction for ${ocrEditWordId}`),
                    )
                  }
                >
                  Apply Correction
                </button>
              </div>
            )}
          </div>
        );

      case 'tables':
        return (
          <div style={panelStyle} data-workspace="tables" role="tabpanel">
            <h3>Interactive Direct-Manipulation Table Extraction & Editor</h3>
            <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
              <button
                style={btnStyle}
                disabled={busy || !filePath}
                onClick={() => {
                  // Bind the result to the file and binder page it was requested for.
                  const requestedPath = filePath;
                  const requestedBinderPage = activeBinderPageId;
                  const seq = ++extractionSeqRef.current;
                  void runTool('document_tables_extract', { path: requestedPath }, (res) => {
                    if (
                      seq !== extractionSeqRef.current ||
                      filePathRef.current !== requestedPath ||
                      binderPageRef.current !== requestedBinderPage
                    ) {
                      setTransferNotice({ text: 'A table extraction for a previous document or page finished late and was discarded.', error: false });
                      return;
                    }
                    // A new extraction drops the old correction and any export prepared from it.
                    chooseExportSource('document');
                    setTablesData(res);
                    setTableEditor(null);
                    setSavedTableCfgMsg('');
                    const baseline = baselineFromExtractedTable(res?.tables?.items?.[0], {
                      key: `${requestedPath}#${seq}`,
                      filePath: requestedPath,
                      binderPageId: requestedBinderPage,
                    });
                    setTableBaseline(baseline);
                    setEditableMatrix(baseline ? baseline.matrix : []);
                    setTransferNotice(
                      baseline
                        ? null
                        : { text: 'No table was found in this document, so there is nothing to send to a native tape.', error: false },
                    );
                  });
                }}
              >
                Extract Tables
              </button>
            </div>
            {savedTableCfgMsg && (
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12, color: colors.ok, marginBottom: 6 }}>
                <span>{savedTableCfgMsg}</span>
                {pendingTableConfigSave && (
                  <button type="button" style={btnStyle} disabled={busy} onClick={confirmSaveTableConfig}>
                    Confirm &amp; Save Config
                  </button>
                )}
              </div>
            )}
            {transferNotice && (
              <div role={transferNotice.error ? 'alert' : 'status'} style={{ fontSize: 12, color: transferNotice.error ? colors.danger : colors.ok, marginBottom: 6 }}>
                {transferNotice.text}
              </div>
            )}
            {!tableBaseline && (
              <div data-testid="table-empty-state" style={{ fontSize: 13, color: colors.muted, margin: '12px 0' }}>
                {filePath
                  ? 'No table yet. Select Extract Tables to read one from this document.'
                  : 'No table yet. Choose a document, then select Extract Tables.'}
              </div>
            )}
            {tableBaseline && <InteractiveTableCorrector
              key={tableBaseline.key}
              initialMatrix={tableBaseline.matrix}
              initialState={tableEditor?.key === tableBaseline.key ? tableEditor.state : undefined}
              tableId={tableBaseline.tableId}
              headerRowCount={tableBaseline.headerRowCount}
              pageIndex={tableBaseline.pageIndex}
              colors={colors}
              onStateChange={(state) => {
                setTableEditor({ key: tableBaseline.key, state });
                // A preview made from an earlier version of the table no longer matches it.
                if (exportSource === 'table') setConversionOut(null);
              }}
              onSaveConfig={(cfg) => { void handleSaveTableConfig(cfg); }}
              onHighlightBbox={(box, label) => setHighlight({ pageIndex, box, label })}
              onSendColumnToTape={(colIdx, mat, config) => {
                setTapeSelectedColsDraft(String(colIdx));
                setEditableMatrix(mat);
                if (!createNativeTapeFromCurrentTable([colIdx], `Table Col ${colIdx + 1}`, config)) {
                  setActiveTab('workpapers');
                }
              }}
              onExportCorrectedTable={(cfg) => {
                setEditableMatrix(cfg.matrix);
                chooseExportSource('table');
                setActiveTab('conversion');
                setStatusMessage(`Ready to export the table as shown (${cfg.matrix.length} rows). Choose a destination.`);
              }}
            />}
          </div>
        );

      case 'financial':
        return (
          <div style={panelStyle} data-workspace="financial" role="tabpanel">
            <h3>Financial Intelligence & Exact-Decimal Discrepancy Inspector</h3>
            <button style={btnStyle} disabled={busy || !filePath} onClick={() => void runTool('document_financial_validate', { path: filePath }, setFinancialData)}>
              Run Hardened Financial Checks
            </button>
            {financialData && (
              <div style={{ marginTop: 12, fontSize: 13 }}>
                <div><strong>Statement Type:</strong> {financialData.classification?.primaryType} (Scale: {financialData.classification?.scaleLabel})</div>
                <div><strong>Discrepancies Found:</strong> {financialData.discrepancyCount}</div>
                <ul style={{ paddingLeft: 18 }}>
                  {(financialData.discrepancies || []).map((d: any) => (
                    <li key={d.discrepancyId} style={{ marginBottom: 6 }}>
                      <strong style={{ color: colors.danger }}>[{d.severity.toUpperCase()} / {d.reviewStatus}] {d.checkType}:</strong> {d.summary}
                      {d.sourceRefs?.[0] && (
                        <button
                          type="button"
                          onClick={() => focusSourceRef(d.sourceRefs[0], d.checkType)}
                          style={{ marginLeft: 8, fontSize: 11, cursor: 'pointer' }}
                        >
                          Highlight Source
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        );

      case 'conversion': {
        const effectiveOutputPath = exportDestPath || (!client.chooseSave && filePath ? `${filePath}.out.${exportFormat}` : '');
        const useExcelSpecialist = exportFormat === 'xlsx';
        const shownTable = tableForExport();
        const exportingTable = exportSource === 'table' && shownTable !== null;
        const shownConfig = shownTable ? currentTableConfig() : null;
        const tableWasCorrected = Boolean(
          tableBaseline && shownConfig && tableDiffersFromExtraction(tableBaseline, shownConfig));
        const tableArgs = exportingTable ? { corrected_table: shownTable } : { profile: excelProfile };
        const exportTool = useExcelSpecialist ? 'document_export_excel' : 'document_export_universal';
        const baseExportArgs: Record<string, unknown> = useExcelSpecialist
          ? { path: filePath, ...tableArgs, output_path: effectiveOutputPath, overwrite: exportOverwrite }
          : { path: filePath, format: exportFormat, output_path: effectiveOutputPath, overwrite: exportOverwrite };
        const invalidateExportPreview = () => {
          setConversionOut(null);
          setExportError('');
        };
        const chooseExportDestination = async () => {
          invalidateExportPreview();
          if (!client.chooseSave) return;
          try {
            const base = filePath ? filePath.replace(/\.[^./\\]+$/, '') : 'export';
            const picked = await client.chooseSave({
              suggestedName: `${base.split(/[\\/]/).pop() || 'export'}${exportingTable ? ' table' : ''}.${exportFormat}`,
              format: exportFormat,
              sourcePath: filePath,
            });
            if (picked) {
              setExportDestPath(picked.path);
              setExportDestExists(Boolean(picked.exists));
              if (!picked.exists) setExportOverwrite(false);
            }
          } catch (err: unknown) {
            setExportError(formatDocIntelError(err));
          }
        };
        const runPreviewExport = () => {
          setExportError('');
          setLastExportedPath('');
          if (!effectiveOutputPath) {
            setExportError('Choose a destination path before previewing export.');
            return;
          }
          if (exportDestExists && !exportOverwrite) {
            setExportError('Destination file already exists. Choose a new destination or explicitly check "Overwrite existing file" before previewing.');
            return;
          }
          void runTool(
            exportTool,
            { ...baseExportArgs, preview_only: true },
            (res) => {
              setConversionOut(res);
              setExportError('');
            },
            (plain) => setExportError(plain),
          );
        };
        const runConfirmExport = () => {
          if (!conversionOut?.confirmToken) return;
          setExportError('');
          // DI-002 FIX: Pass the EXACT same overwrite & options that were previewed!
          const confirmArgs: Record<string, unknown> = useExcelSpecialist
            ? {
                path: filePath,
                ...tableArgs,
                output_path: conversionOut.plannedOutput,
                overwrite: Boolean(conversionOut.overwrite),
                confirm_token: conversionOut.confirmToken,
              }
            : {
                path: filePath,
                format: exportFormat,
                output_path: conversionOut.plannedOutput,
                overwrite: Boolean(conversionOut.overwrite),
                confirm_token: conversionOut.confirmToken,
              };
          void runTool(
            exportTool,
            confirmArgs,
            (res) => {
              setConversionOut(res);
              const written = res?.outputPath || res?.output_path || conversionOut.plannedOutput || effectiveOutputPath;
              setLastExportedPath(String(written || ''));
              setExportError('');
            },
            (plain) => setExportError(plain),
          );
        };

        return (
          <div style={panelStyle} data-workspace="conversion" role="tabpanel">
            <h3>Universal 16-Format Conversion &amp; Accounting Export Hub</h3>
            <p style={{ fontSize: 12, color: colors.muted }}>
              Original source PDF is strictly preserved (never modified in place). Preview binds destination, format, profile, and overwrite choice to a single-use token.
            </p>
            {shownTable && (
              <fieldset style={{ border: `1px solid ${colors.border}`, borderRadius: 4, padding: 8, marginBottom: 10, fontSize: 12 }}>
                <legend>What to export</legend>
                <label style={{ display: 'block', marginBottom: 4 }}>
                  <input type="radio" name="docintel-export-source" checked={!exportingTable} disabled={busy} onChange={() => chooseExportSource('document')} />{' '}
                  Whole document, read from the PDF
                </label>
                <label style={{ display: 'block' }}>
                  <input type="radio" name="docintel-export-source" checked={exportingTable} disabled={busy} onChange={() => chooseExportSource('table')} />{' '}
                  Only the table on the Table Extraction tab, exactly as shown (Excel)
                </label>
                {!exportingTable && tableWasCorrected && (
                  <div role="status" style={{ color: colors.warn, marginTop: 6 }}>
                    Your table corrections are not in this export.
                  </div>
                )}
              </fieldset>
            )}
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 10 }}>
              <select
                aria-label="Export format"
                value={exportFormat}
                disabled={exportingTable}
                onChange={(e) => {
                  const nextFmt = e.target.value;
                  setExportFormat(nextFmt);
                  setExportDestPath('');
                  setExportDestExists(false);
                  invalidateExportPreview();
                }}
                style={{ padding: 6, borderRadius: 4, border: `1px solid ${colors.border}`, background: colors.bg, color: colors.text }}
              >
                {['xlsx', 'docx', 'pptx', 'csv', 'tsv', 'json', 'xml', 'html', 'markdown', 'txt', 'rtf', 'png', 'jpeg', 'tiff', 'webp', 'svg'].map((f) => (
                  <option key={f} value={f}>{f.toUpperCase()}</option>
                ))}
              </select>
              {useExcelSpecialist && !exportingTable && (
                <select
                  aria-label="Excel accounting profile"
                  value={excelProfile}
                  onChange={(e) => {
                    setExcelProfile(e.target.value);
                    invalidateExportPreview();
                  }}
                  style={{ padding: 6, borderRadius: 4, border: `1px solid ${colors.border}`, background: colors.bg, color: colors.text }}
                >
                  <option value="editable_accounting">Editable Accounting Workbook</option>
                  <option value="exact_appearance">Exact Visual Layout</option>
                  <option value="normalized_transactions">Normalized Transaction Data</option>
                  <option value="evidence_linked">Evidence-Linked Workpaper</option>
                  <option value="prior_year_comparison">Prior-Year Comparison</option>
                  <option value="reconciliation_review">Reconciliation &amp; Exception Review</option>
                </select>
              )}
              {client.chooseSave && (
                <button type="button" style={btnStyle} disabled={busy || !filePath} onClick={() => void chooseExportDestination()}>
                  Choose Destination…
                </button>
              )}
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 12 }}>
                <input
                  type="checkbox"
                  aria-label="Overwrite existing file"
                  checked={exportOverwrite}
                  onChange={(e) => {
                    setExportOverwrite(e.target.checked);
                    invalidateExportPreview();
                  }}
                />
                Overwrite existing file
              </label>
            </div>

            <div style={{ fontSize: 12, marginBottom: 8 }}>
              <strong>Destination:</strong> <code>{effectiveOutputPath || '(choose a destination)'}</code>
              {exportDestExists && (
                <span style={{ marginLeft: 8, color: colors.warn, fontWeight: 600 }}>
                  File exists — {exportOverwrite ? 'overwrite explicitly enabled' : 'collision blocked unless Overwrite is checked'}
                </span>
              )}
            </div>

            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 10 }}>
              <button style={btnStyle} disabled={busy || !filePath} onClick={runPreviewExport}>
                Preview Export (Parameter-Bound Token)
              </button>
              {conversionOut?.confirmToken && (
                <>
                  <button style={btnStyle} disabled={busy} onClick={runConfirmExport}>
                    Confirm &amp; Write
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      invalidateExportPreview();
                      setStatusMessage('Export preview cancelled; no file written.');
                    }}
                    style={{ padding: '6px 10px', cursor: 'pointer' }}
                  >
                    Cancel Preview
                  </button>
                </>
              )}
              {exportError && (
                <button type="button" disabled={busy || !filePath} onClick={runPreviewExport} style={{ padding: '6px 10px', cursor: 'pointer' }}>
                  Retry Preview
                </button>
              )}
              {lastExportedPath && client.revealFile && (
                <button
                  type="button"
                  style={btnStyle}
                  onClick={() =>
                    void client.revealFile?.(lastExportedPath).then((res) => {
                      if (res && !res.ok) {
                        const plain = formatDocIntelError(res.error);
                        setExportError(plain);
                        setStatusMessage(plain);
                      }
                    }).catch((err) => {
                      const plain = formatDocIntelError(err);
                      setExportError(plain);
                      setStatusMessage(plain);
                    })
                  }
                >
                  Reveal Exported File
                </button>
              )}
            </div>

            {exportError && (
              <div role="alert" style={{ color: colors.danger, fontSize: 12, marginBottom: 8 }}>
                {exportError}
              </div>
            )}
            {lastExportedPath && (
              <div style={{ color: colors.ok, fontSize: 12, marginBottom: 8 }}>
                Saved successfully to <code>{lastExportedPath}</code> (source document unchanged).
              </div>
            )}
            {conversionOut?.confirmToken && (
              <div role="status" data-testid="export-plan" style={{ fontSize: 12 }}>
                Ready to save {String(conversionOut.outputFormat || exportFormat).toUpperCase()} to <code>{conversionOut.plannedOutput}</code>
                {conversionOut.overwrite ? ', replacing the file there' : ''}. Nothing is written until you confirm.
              </div>
            )}
          </div>
        );
      }

      case 'batch':
        return (
          <div style={panelStyle} data-workspace="batch" role="tabpanel">
            <h3>Industrial Batch Processing &amp; Crash-Safe Queue</h3>
            <p style={{ fontSize: 12, color: colors.muted }}>
              Each run asks where to save, then writes its files to a new folder there.
            </p>
            <div style={{ display: 'flex', gap: 8 }}>
              <button style={btnStyle} disabled={busy || !filePath || !client.chooseOutputFolder} onClick={() => void runBatch('accounting')}>
                Run Accounting Pipeline Recipe
              </button>
              <button style={btnStyle} disabled={busy || !filePath || !client.chooseOutputFolder} onClick={() => void runBatch('tax_organizer')}>
                Run Tax Organizer Recipe
              </button>
            </div>
            {batchNotice && (
              <div role={batchNotice.error ? 'alert' : 'status'} style={{ fontSize: 12, marginTop: 8, color: batchNotice.error ? colors.danger : colors.ok }}>
                {batchNotice.text}
              </div>
            )}
            {Array.isArray(batchData?.summary?.items) && (
              <ul data-testid="batch-result" style={{ fontSize: 12, marginTop: 8, paddingLeft: 18 }}>
                {batchData.summary.items.map((item: any) => (
                  <li key={item.itemId}>{batchItemText(item)}</li>
                ))}
              </ul>
            )}
          </div>
        );

      case 'separation':
        return (
          <div style={panelStyle} data-workspace="separation" role="tabpanel">
            <h3>Intelligent Document Separation &amp; Duplicate Page Guard</h3>
            <button style={btnStyle} disabled={busy || !filePath} onClick={() => void runTool('document_separation_detect', { path: filePath }, setSeparationData)}>
              Detect Document Boundaries
            </button>
            {separationData?.groups && (
              <ul style={{ marginTop: 10, fontSize: 13 }}>
                {separationData.groups.map((g: any) => (
                  <li key={g.groupId}>
                    <strong>{g.title}</strong> ({g.category}) — Pages: {(g.pageNumbers || []).join(', ')}
                  </li>
                ))}
              </ul>
            )}
          </div>
        );

      case 'tax':
        return (
          <div style={panelStyle} data-workspace="tax" role="tabpanel">
            <h3>US Tax Document Recognition (19 IRS Forms, Date-Role Guard)</h3>
            <button style={btnStyle} disabled={busy || !filePath} onClick={() => void runTool('document_tax_recognize', { path: filePath }, setTaxData)}>
              Recognize Tax Form
            </button>
            {taxData && (
              <div style={{ marginTop: 10, fontSize: 13 }}>
                <div><strong>Form:</strong> {taxData.formType || 'None'} | <strong>Tax Year:</strong> {taxData.taxYear || 'Unknown'} | <strong>Verified Revision:</strong> {String(taxData.revisionVerified)}</div>
                <div style={{ color: colors.muted }}>{taxData.redactedSummary}</div>
                <ul>
                  {(taxData.boxes || []).map((b: any) => (
                    <li key={b.boxNumber}>
                      <strong>Box {b.boxNumber}</strong> ({b.label}): {b.rawValue}
                      {b.sourceRef && (
                        <button type="button" onClick={() => focusSourceRef(b.sourceRef, `Box ${b.boxNumber}`)} style={{ marginLeft: 8, fontSize: 11 }}>
                          Locate
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        );

      case 'workpapers': {
        // One parse of the raw draft drives Create, Append and the inline error. No default column.
        const tapeColumns = parseTapeColumnsDraft(tapeSelectedColsDraft);

        const handleCreateNativeTape = () => {
          if (!tapeColumns.ok) {
            setStatusMessage(tapeColumns.message);
            return;
          }
          const selectedCols = tapeColumns.cols;
          const title = tableBaseline?.tableId ? `Table ${tableBaseline.tableId}` : 'DocIntel Footing';
          if (createNativeTapeFromCurrentTable(selectedCols, title)) return;
          if (!filePath) return;
          // The engine tape reads the original file, not the edited table, so it
          // is only used while the loaded table is untouched.
          const config = currentTableConfig();
          if (tableBaseline && config && tableDiffersFromExtraction(tableBaseline, config)) {
            notifyTransfer(
              'The table has corrections that the engine tape cannot see, so no tape was created. Open the binder and create a native tape from the corrected table.',
              true,
            );
            return;
          }
          void runTool('document_workpaper_create_tape', { path: filePath, col_index: selectedCols[0] }, setWorkpaperData);
        };

        const handleAppendNativeTape = () => {
          if (!tapeColumns.ok) {
            setStatusMessage(tapeColumns.message);
            return;
          }
          const selectedCols = tapeColumns.cols;
          const targetId = appendTapeId || nativeTapes[0]?.id || '';
          if (!onAppendNativeTape || !targetId) return;
          const transfer = convertCurrentTable();
          if (!transfer.ok) {
            notifyTransfer(transfer.error, true);
            return;
          }
          const cells: ExtractedCellInput[] = selectAppendCells(transfer.cells, selectedCols, 0);
          if (cells.length === 0) {
            notifyTransfer('The selected column(s) have no data rows to append. Header, subtotal and total rows are never appended.', true);
            return;
          }
          const res = onAppendNativeTape({ tapeId: targetId, cells });
          notifyTransfer([res.message, ...(res.ok ? transfer.notes : [])].join(' '), !res.ok);
        };

        return (
          <div style={panelStyle} data-workspace="workpapers" role="tabpanel">
            <h3>Native Binder Calculator Tapes &amp; Open Exception Guard</h3>
            <p style={{ fontSize: 12, color: colors.muted }}>
              Creates and appends directly into LedgerPDF&apos;s authoritative native Session calculator tapes (with evidence rectangles &amp; undo history). Marking a page Reviewed never silently closes or waives unresolved footing exceptions.
            </p>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 10 }}>
              <label style={{ fontSize: 12 }}>
                Column(s) (0-based CSV):{' '}
                <input
                  aria-label="Selected table columns"
                  aria-invalid={!tapeColumns.ok}
                  aria-describedby="docintel-tape-cols-hint"
                  value={tapeSelectedColsDraft}
                  onChange={(e) => setTapeSelectedColsDraft(e.target.value)}
                  style={{ width: 70, padding: 4, borderRadius: 4, border: `1px solid ${tapeColumns.ok ? colors.border : colors.danger}`, background: colors.bg, color: colors.text }}
                />
              </label>
              <button style={btnStyle} disabled={busy || !tapeColumns.ok || (!filePath && editableMatrix.length === 0)} onClick={handleCreateNativeTape} aria-describedby="docintel-tape-cols-hint">
                Create Native Footing Tape
              </button>
              {onAppendNativeTape && nativeTapes.length > 0 && (
                <>
                  <select
                    aria-label="Target native tape"
                    value={appendTapeId || nativeTapes[0]?.id || ''}
                    onChange={(e) => setAppendTapeId(e.target.value)}
                    style={{ padding: 5, borderRadius: 4, border: `1px solid ${colors.border}`, background: colors.bg, color: colors.text }}
                  >
                    {nativeTapes.map((t) => (
                      <option key={t.id} value={t.id}>{t.title || t.id} ({t.entryCount} lines)</option>
                    ))}
                  </select>
                  <button type="button" style={btnStyle} disabled={busy || !tapeColumns.ok} onClick={handleAppendNativeTape} aria-describedby="docintel-tape-cols-hint">
                    Append to Existing Tape
                  </button>
                </>
              )}
              <button style={btnStyle} disabled={busy || !filePath} onClick={() => void runTool('document_workpaper_sync_exceptions', { path: filePath }, setWorkpaperData)}>
                Sync Open Exceptions
              </button>
            </div>
            <div id="docintel-tape-cols-hint" aria-live="polite" style={{ fontSize: 12, marginBottom: 8, color: tapeColumns.ok ? colors.muted : colors.danger }}>
              {!tapeColumns.ok
                ? `${tapeColumns.message} Create and Append are unavailable until the columns are valid.`
                : tapeColumns.duplicatesRemoved > 0
                  ? `Repeated columns are used once: ${tapeColumns.cols.join(', ')}.`
                  : null}
            </div>
            {transferNotice && (
              <div role={transferNotice.error ? 'alert' : 'status'} style={{ fontSize: 12, color: transferNotice.error ? colors.danger : colors.ok, marginBottom: 8 }}>
                {transferNotice.text}
              </div>
            )}
            {nativeTapes.length > 0 && (
              <div style={{ marginBottom: 10, fontSize: 12 }}>
                <strong>Live Native Binder Tapes ({nativeTapes.length}):</strong>
                <ul style={{ paddingLeft: 18, marginTop: 4 }}>
                  {nativeTapes.map((t) => (
                    <li key={t.id} style={{ marginBottom: 4 }}>
                      <strong>{t.title || t.id}</strong> — {t.entryCount} entries
                      {t.openExceptionCount > 0 && (
                        <span style={{ color: colors.danger, marginLeft: 6 }}>({t.openExceptionCount} open exception)</span>
                      )}
                      {onJumpToNativeTape && (
                        <button type="button" onClick={() => onJumpToNativeTape(t.id)} style={{ marginLeft: 8, fontSize: 11, cursor: 'pointer' }}>
                          Open in Binder
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {workpaperData?.computedTotal !== undefined && (
              <div data-testid="engine-tape" style={{ fontSize: 12, marginTop: 10 }}>
                <strong>{workpaperData.title}</strong>: {(workpaperData.items || []).length} lines, total {workpaperData.computedTotal}
                {workpaperData.targetTotal != null && `, printed total ${workpaperData.targetTotal}, difference ${workpaperData.variance}`}
              </div>
            )}
            {Array.isArray(workpaperData?.exceptions) && (
              <div data-testid="open-exceptions" style={{ fontSize: 12, marginTop: 10 }}>
                <strong>
                  {workpaperData.totalOpenExceptions === 0
                    ? 'No open exceptions were found.'
                    : `${workpaperData.totalOpenExceptions} open ${workpaperData.totalOpenExceptions === 1 ? 'exception' : 'exceptions'}`}
                </strong>
                <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                  {workpaperData.exceptions.map((e: any) => (
                    <li key={e.exceptionId}>
                      {e.summary}
                      {e.difference != null && ` (difference ${e.difference})`}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        );
      }

      case 'settings':
        return (
          <div style={panelStyle} data-workspace="settings" role="tabpanel">
            <h3>Workspace Preferences (Persisted Locally)</h3>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, fontSize: 13 }}>
              <label>
                Preferred OCR Backend:{' '}
                <select
                  aria-label="Preferred OCR backend"
                  value={prefs.preferredOcrBackend}
                  onChange={(e) => updatePrefs({ preferredOcrBackend: e.target.value as WorkspacePreferences['preferredOcrBackend'] })}
                >
                  <option value="auto">Auto (Platform Best Available)</option>
                  <option value="tesseract">Tesseract (Local)</option>
                  <option value="macos-vision">Apple Vision (macOS Only)</option>
                  <option value="onnxruntime">ONNX Runtime (Local Model Required)</option>
                  <option value="windows-ocr">Windows OCR (Windows Only)</option>
                </select>
              </label>
              <label>
                Preview Pane Width ({prefs.previewWidthPx}px):{' '}
                <input
                  aria-label="Preview pane width"
                  type="range"
                  min={260}
                  max={640}
                  value={prefs.previewWidthPx}
                  onChange={(e) => updatePrefs({ previewWidthPx: Number(e.target.value) })}
                />
              </label>
            </div>
          </div>
        );
    }
  };

  return (
    <div
      data-theme={theme}
      style={{
        background: colors.bg,
        color: colors.text,
        minHeight: '100vh',
        fontFamily: 'system-ui, -apple-system, sans-serif',
        display: 'flex',
        flexDirection: 'column',
      }}
    >
      <header
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: '10px 16px',
          borderBottom: `1px solid ${colors.border}`,
          background: colors.surface,
          gap: 12,
          flexWrap: 'wrap',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <button
            type="button"
            aria-label={prefs.navCollapsed ? 'Expand navigation' : 'Collapse navigation'}
            onClick={() => updatePrefs({ navCollapsed: !prefs.navCollapsed })}
            style={{ padding: '4px 8px', cursor: 'pointer' }}
          >
            {prefs.navCollapsed ? '»' : '«'}
          </button>
          <strong style={{ fontSize: 16 }}>LedgerPDF Document Intelligence</strong>
          <span role="status" aria-live="polite" data-tool-state={toolState} style={{ fontSize: 12, color: colors.muted }}>
            {statusMessage}
          </span>
          {busy && (
            <>
              <progress aria-label="Operation progress" value={progressPct} max={100} style={{ width: 90 }} />
              <button type="button" onClick={cancelRunning} style={{ fontSize: 11, color: colors.danger, cursor: 'pointer' }}>
                Cancel
              </button>
            </>
          )}
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          {client.chooseFile && (
            <button
              type="button"
              style={btnStyle}
              disabled={busy}
              onClick={async () => {
                const seq = ++choiceSeqRef.current;
                try {
                  const picked = await client.chooseFile?.();
                  if (seq !== choiceSeqRef.current || !picked?.path) return;
                  setSourceNotice('');
                  switchDocument(picked.path, 0);
                  setStatusMessage(`Selected ${picked.name}`);
                } catch (err) {
                  if (seq !== choiceSeqRef.current) return;
                  const plain = formatDocIntelError(err);
                  setSourceNotice(plain);
                  setStatusMessage(plain);
                }
              }}
            >
              {filePath ? 'Choose a different PDF…' : 'Choose Document…'}
            </button>
          )}
          {availableDemoFiles.length > 0 && (
            <select
              aria-label="Active synthetic document"
              value={filePath}
              onChange={(e) => switchDocument(e.target.value)}
              style={{ padding: 5, borderRadius: 4, border: `1px solid ${colors.border}`, background: colors.bg, color: colors.text }}
            >
              {availableDemoFiles.map((df) => (
                <option key={df.path} value={df.path}>{df.label}</option>
              ))}
            </select>
          )}
          <select
            aria-label="Theme mode"
            value={theme}
            onChange={(e) => updatePrefs({ theme: e.target.value as ThemeMode })}
            style={{ padding: 5, borderRadius: 4, border: `1px solid ${colors.border}`, background: colors.bg, color: colors.text }}
          >
            <option value="light">Light Theme</option>
            <option value="dark">Dark Theme</option>
            <option value="high-contrast">High Contrast</option>
          </select>
          {onClose && (
            <button
              type="button"
              aria-label="Close Document Intelligence"
              onClick={onClose}
              style={{ padding: '5px 10px', borderRadius: 4, border: `1px solid ${colors.border}`, background: colors.bg, color: colors.text, cursor: 'pointer', fontWeight: 600 }}
            >
              Close
            </button>
          )}
        </div>
      </header>

      {sourceNotice && (
        <div
          role="status"
          style={{
            padding: '8px 16px',
            background: colors.surface,
            borderBottom: `1px solid ${colors.border}`,
            fontSize: 13,
            color: colors.warn,
          }}
        >
          {sourceNotice}
        </div>
      )}

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: `${prefs.navCollapsed ? '56px' : '220px'} 1fr ${prefs.previewWidthPx}px`,
          gap: 12,
          padding: 12,
          flex: 1,
        }}
      >
        <nav
          aria-label="Document Intelligence Workspaces"
          role="tablist"
          aria-orientation="vertical"
          style={{ ...panelStyle, padding: 8, overflowY: 'auto' }}
        >
          {WORKSPACE_TABS.map((tab) => {
            const active = tab.id === activeTab;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={active}
                aria-current={active ? 'page' : undefined}
                title={`${tab.label} (Alt+${tab.shortKey})`}
                onClick={() => setActiveTab(tab.id)}
                style={{
                  width: '100%',
                  textAlign: 'left',
                  padding: '7px 8px',
                  marginBottom: 4,
                  borderRadius: 6,
                  border: `1px solid ${active ? colors.accent : 'transparent'}`,
                  background: active ? colors.accent : 'transparent',
                  color: active ? colors.accentText : colors.text,
                  cursor: 'pointer',
                  fontSize: 12,
                  fontWeight: active ? 700 : 500,
                }}
              >
                <span>{prefs.navCollapsed ? tab.shortKey.toUpperCase() : tab.label}</span>
                {!prefs.navCollapsed && <span style={{ float: 'right', opacity: 0.7, fontSize: 10 }}>Alt+{tab.shortKey}</span>}
              </button>
            );
          })}
        </nav>

        <main>{renderActiveWorkspace()}</main>

        <aside style={panelStyle} aria-label="Source Document Preview">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <strong style={{ fontSize: 13 }}>Source Page {pageIndex + 1}</strong>
            <div style={{ display: 'flex', gap: 4 }}>
              <button type="button" onClick={() => setPageIndex((p) => Math.max(0, p - 1))}>Prev</button>
              <button type="button" onClick={() => setPageIndex((p) => p + 1)}>Next</button>
              <button type="button" onClick={() => setZoom((z) => Math.max(0.5, Number((z - 0.15).toFixed(2))))}>-</button>
              <span style={{ fontSize: 12, padding: '2px 4px' }}>{Math.round(zoom * 100)}%</span>
              <button type="button" onClick={() => setZoom((z) => Math.min(2.5, Number((z + 0.15).toFixed(2))))}>+</button>
            </div>
          </div>
          <div style={{ overflow: 'auto', maxHeight: '72vh', border: `1px solid ${colors.border}`, background: '#fff', position: 'relative' }}>
            {pagePng ? (
              <div style={{ position: 'relative', width: `${Math.round(zoom * 100)}%` }}>
                <img src={pagePng} alt={`PDF page ${pageIndex + 1}`} style={{ width: '100%', display: 'block' }} />
                {highlight && highlight.pageIndex === pageIndex && (
                  <div
                    title={highlight.label}
                    style={{
                      position: 'absolute',
                      left: `${highlight.box[0] * 100}%`,
                      top: `${highlight.box[1] * 100}%`,
                      width: `${Math.max(1, (highlight.box[2] - highlight.box[0]) * 100)}%`,
                      height: `${Math.max(1, (highlight.box[3] - highlight.box[1]) * 100)}%`,
                      border: '2px solid #ef4444',
                      background: 'rgba(239, 68, 68, 0.2)',
                      pointerEvents: 'none',
                    }}
                  />
                )}
              </div>
            ) : (
              <div style={{ padding: 24, color: '#64748b', fontSize: 12 }}>Select a PDF to render local preview.</div>
            )}
          </div>
        </aside>
      </div>
    </div>
  );
};

export default DocumentIntelligenceWorkspace;
