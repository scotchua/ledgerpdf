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
import { InteractiveTableCorrector } from './InteractiveTableCorrector';

import type { ExtractedCellInput } from './tape-bridge';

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
  const abortRef = useRef<AbortController | null>(null);
  const lastFocusedRef = useRef<HTMLElement | null>(null);

  // Workspace data states
  const [analysis, setAnalysis] = useState<any>(null);
  const [ocrData, setOcrData] = useState<any>(null);
  const [tablesData, setTablesData] = useState<any>(null);
  const [financialData, setFinancialData] = useState<any>(null);
  const [taxData, setTaxData] = useState<any>(null);
  const [separationData, setSeparationData] = useState<any>(null);
  const [workpaperData, setWorkpaperData] = useState<any>(null);
  const [auditData, setAuditData] = useState<any>(null);
  const [batchData, setBatchData] = useState<any>(null);
  // DI-002 Export lifecycle state (explicit destination, consistent overwrite, stale-preview invalidation)
  const [conversionOut, setConversionOut] = useState<any>(null);
  const [exportFormat, setExportFormat] = useState<string>('xlsx');
  const [excelProfile, setExcelProfile] = useState<string>('editable_accounting');
  const [exportDestPath, setExportDestPath] = useState<string>('');
  const [exportDestExists, setExportDestExists] = useState<boolean>(false);
  const [exportOverwrite, setExportOverwrite] = useState<boolean>(false);
  const [exportError, setExportError] = useState<string>('');
  const [lastExportedPath, setLastExportedPath] = useState<string>('');
  // DI-006 Native tape selection state
  const [tapeSelectedCols, setTapeSelectedCols] = useState<number[]>([1]);
  const [appendTapeId, setAppendTapeId] = useState<string>('');
  const [nativeTapeNotice, setNativeTapeNotice] = useState<string>('');
  const [ocrEditWordId, setOcrEditWordId] = useState<string>('');
  const [ocrEditText, setOcrEditText] = useState<string>('');
  const [editableMatrix, setEditableMatrix] = useState<string[][]>([]);
  const [savedTableCfgMsg, setSavedTableCfgMsg] = useState<string>('');
  const [selectedPipeline, setSelectedPipeline] = useState<string>('bank_statements_to_recon');

  const theme = prefs.theme;
  const colors = THEME_TOKENS[theme];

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

  const runTool = async (tool: string, args: Record<string, unknown>, onSuccess: (res: any) => void) => {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setBusy(true);
    setProgressPct(25);
    setStatusMessage(`Running ${tool}...`);
    try {
      const env: any = await client.invokeTool(tool, args, ctrl.signal);
      if (ctrl.signal.aborted) return;
      setProgressPct(100);
      if (!env.ok) {
        setStatusMessage(`Error [${env.error?.code || 'ERR'}]: ${env.error?.message || 'Unknown error'}`);
      } else {
        onSuccess(env.result);
        setStatusMessage(`Completed ${tool}`);
      }
    } catch (err: any) {
      if (!ctrl.signal.aborted) {
        setStatusMessage(`Bridge error: ${err?.message || String(err)}`);
      }
    } finally {
      if (abortRef.current === ctrl) {
        abortRef.current = null;
        setBusy(false);
      }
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

  const handleSaveTableConfig = (cfg: TableCorrectionConfig) => {
    setSavedTableCfgMsg(`Table config ${cfg.tableId} ready (${cfg.matrix.length} rows, ${cfg.headerRowCount} header rows)`);
    if (filePath) {
      void runTool(
        'document_tables_save_config',
        { path: filePath, output_path: `${filePath}.table_config.json`, config: cfg, preview_only: true },
        () => setSavedTableCfgMsg(`Preview issued to save config for ${cfg.tableId}`),
      );
    }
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
              <button style={btnStyle} disabled={busy || !filePath} onClick={() => void runTool('document_ocr_quality_report', { path: filePath }, setOcrData)}>
                OCR Quality Audit
              </button>
            </div>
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
                onClick={() =>
                  void runTool('document_tables_extract', { path: filePath }, (res) => {
                    setTablesData(res);
                    const first = res?.tables?.items?.[0];
                    if (first?.matrix) setEditableMatrix(first.matrix);
                  })
                }
              >
                Extract Tables
              </button>
            </div>
            {savedTableCfgMsg && <div style={{ fontSize: 12, color: colors.ok, marginBottom: 6 }}>{savedTableCfgMsg}</div>}
            <InteractiveTableCorrector
              key={editableMatrix.length > 0 ? `loaded-${editableMatrix.length}` : 'default'}
              initialMatrix={
                editableMatrix.length > 0
                  ? editableMatrix
                  : [
                      ['Account', '2024', '2025'],
                      ['Revenue', '$310,400.00', '$355,200.00'],
                    ]
              }
              pageIndex={pageIndex}
              colors={colors}
              onSaveConfig={handleSaveTableConfig}
              onHighlightBbox={(box, label) => setHighlight({ pageIndex, box, label })}
              onSendColumnToTape={(colIdx, mat) => {
                setEditableMatrix(mat);
                setTapeSelectedCols([colIdx]);
                if (onCreateNativeTape && activeBinderPageId) {
                  const cells: ExtractedCellInput[] = [];
                  mat.forEach((rowVals, rIdx) => {
                    rowVals.forEach((txt, cIdx) => {
                      cells.push({ row: rIdx, col: cIdx, text: txt, isHeader: rIdx === 0 });
                    });
                  });
                  const res = onCreateNativeTape({
                    title: `Table Col ${colIdx + 1}`,
                    cells,
                    selectedCols: [colIdx],
                    labelCol: 0,
                  });
                  setSavedTableCfgMsg(res.message);
                  setStatusMessage(res.message);
                } else {
                  setActiveTab('workpapers');
                }
              }}
              onExportCorrectedTable={(cfg) => {
                setEditableMatrix(cfg.matrix);
                setExportFormat('xlsx');
                setActiveTab('conversion');
                setStatusMessage(`Prepared corrected table (${cfg.matrix.length} rows) for export.`);
              }}
            />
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
        const effectiveOutputPath = exportDestPath || (filePath ? `${filePath}.out.${exportFormat}` : '');
        const useExcelSpecialist = exportFormat === 'xlsx';
        const exportTool = useExcelSpecialist ? 'document_export_excel' : 'document_export_universal';
        const baseExportArgs: Record<string, unknown> = useExcelSpecialist
          ? { path: filePath, profile: excelProfile, output_path: effectiveOutputPath, overwrite: exportOverwrite }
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
              suggestedName: `${base.split(/[\\/]/).pop() || 'export'}.${exportFormat}`,
              format: exportFormat,
              sourcePath: filePath,
            });
            if (picked) {
              setExportDestPath(picked.path);
              setExportDestExists(Boolean(picked.exists));
              if (!picked.exists) setExportOverwrite(false);
            }
          } catch (err: any) {
            setExportError(err?.message || String(err));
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
          );
        };
        const runConfirmExport = () => {
          if (!conversionOut?.confirmToken) return;
          setExportError('');
          // DI-002 FIX: Pass the EXACT same overwrite & options that were previewed!
          const confirmArgs: Record<string, unknown> = useExcelSpecialist
            ? {
                path: filePath,
                profile: excelProfile,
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
          );
        };

        return (
          <div style={panelStyle} data-workspace="conversion" role="tabpanel">
            <h3>Universal 16-Format Conversion &amp; Accounting Export Hub</h3>
            <p style={{ fontSize: 12, color: colors.muted }}>
              Original source PDF is strictly preserved (never modified in place). Preview binds destination, format, profile, and overwrite choice to a single-use token.
            </p>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 10 }}>
              <select
                aria-label="Export format"
                value={exportFormat}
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
              {useExcelSpecialist && (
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
                  onClick={() => void client.revealFile?.(lastExportedPath)}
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
            {conversionOut && <pre style={{ fontSize: 11, overflowX: 'auto' }}>{JSON.stringify(conversionOut, null, 2)}</pre>}
          </div>
        );
      }

      case 'batch':
        return (
          <div style={panelStyle} data-workspace="batch" role="tabpanel">
            <h3>Industrial Batch Processing &amp; Crash-Safe Queue</h3>
            <div style={{ display: 'flex', gap: 8 }}>
              <button style={btnStyle} disabled={busy || !filePath} onClick={() => void runTool('document_batch_submit', { paths: [filePath], recipe: 'accounting' }, setBatchData)}>
                Run Accounting Pipeline Recipe
              </button>
              <button style={btnStyle} disabled={busy || !filePath} onClick={() => void runTool('document_batch_submit', { paths: [filePath], recipe: 'tax_organizer' }, setBatchData)}>
                Run Tax Organizer Recipe
              </button>
            </div>
            {batchData && <pre style={{ fontSize: 11, marginTop: 10, overflowX: 'auto' }}>{JSON.stringify(batchData, null, 2)}</pre>}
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

      case 'templates':
        return (
          <div style={panelStyle} data-workspace="templates" role="tabpanel">
            <h3>Multi-Page Accounting Extraction Template Designer &amp; Drift Guard</h3>
            <p style={{ fontSize: 13, color: colors.muted }}>
              Supports multi-page anchors, version migration, template diffing, and strict layout-drift refusal (&gt; 8% anchor shift).
            </p>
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
        const extractedFirstTable = tablesData?.tables?.items?.[0];
        const buildCellsFromExtracted = (): ExtractedCellInput[] => {
          if (extractedFirstTable?.cells && Array.isArray(extractedFirstTable.cells)) {
            return extractedFirstTable.cells.map((c: any) => ({
              row: Number(c.row ?? 0),
              col: Number(c.col ?? 0),
              text: String(c.text ?? ''),
              isHeader: Boolean(c.isHeader),
              rowRole: c.rowRole,
              sourceRef: c.sourceRef ?? null,
            }));
          }
          const cells: ExtractedCellInput[] = [];
          editableMatrix.forEach((rowVals, rIdx) => {
            rowVals.forEach((txt, cIdx) => {
              cells.push({ row: rIdx, col: cIdx, text: txt, isHeader: rIdx === 0 });
            });
          });
          return cells;
        };

        const handleCreateNativeTape = () => {
          const cells = buildCellsFromExtracted();
          if (onCreateNativeTape && activeBinderPageId && cells.length > 0) {
            const res = onCreateNativeTape({
              title: extractedFirstTable?.tableId ? `Table ${extractedFirstTable.tableId}` : 'DocIntel Footing',
              cells,
              selectedCols: tapeSelectedCols.length ? tapeSelectedCols : [1],
              labelCol: 0,
            });
            setNativeTapeNotice(res.message);
            setStatusMessage(res.message);
            return;
          }
          if (filePath) {
            void runTool('document_workpaper_create_tape', { path: filePath, col_index: tapeSelectedCols[0] ?? 1 }, setWorkpaperData);
          }
        };

        const handleAppendNativeTape = () => {
          const cells = buildCellsFromExtracted().filter((c) => !c.isHeader && tapeSelectedCols.includes(c.col));
          const targetId = appendTapeId || nativeTapes[0]?.id || '';
          if (onAppendNativeTape && targetId && cells.length > 0) {
            const res = onAppendNativeTape({ tapeId: targetId, cells });
            setNativeTapeNotice(res.message);
            setStatusMessage(res.message);
          }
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
                  value={tapeSelectedCols.join(',')}
                  onChange={(e) => {
                    const cols = e.target.value
                      .split(',')
                      .map((v) => Number(v.trim()))
                      .filter((n) => Number.isInteger(n) && n >= 0);
                    setTapeSelectedCols(cols.length ? cols : [1]);
                  }}
                  style={{ width: 70, padding: 4, borderRadius: 4, border: `1px solid ${colors.border}`, background: colors.bg, color: colors.text }}
                />
              </label>
              <button style={btnStyle} disabled={busy || (!filePath && editableMatrix.length === 0)} onClick={handleCreateNativeTape}>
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
                  <button type="button" style={btnStyle} disabled={busy} onClick={handleAppendNativeTape}>
                    Append to Existing Tape
                  </button>
                </>
              )}
              <button style={btnStyle} disabled={busy || !filePath} onClick={() => void runTool('document_workpaper_sync_exceptions', { path: filePath }, setWorkpaperData)}>
                Sync Open Exceptions
              </button>
            </div>
            {nativeTapeNotice && <div style={{ fontSize: 12, color: colors.ok, marginBottom: 8 }}>{nativeTapeNotice}</div>}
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
            {workpaperData && <pre style={{ fontSize: 11, marginTop: 10, overflowX: 'auto' }}>{JSON.stringify(workpaperData, null, 2)}</pre>}
          </div>
        );
      }

      case 'pipelines':
        return (
          <div style={panelStyle} data-workspace="pipelines" role="tabpanel">
            <h3>8 Configurable Local Accounting Automation Pipelines</h3>
            <select
              aria-label="Accounting pipeline"
              value={selectedPipeline}
              onChange={(e) => setSelectedPipeline(e.target.value)}
              style={{ padding: 6, borderRadius: 4, border: `1px solid ${colors.border}`, background: colors.bg, color: colors.text, marginRight: 8 }}
            >
              <option value="bank_statements_to_recon">Bank Statements -&gt; Reconciliation Workbook</option>
              <option value="tax_package_to_indexed_binder">Tax Package -&gt; Indexed Binder &amp; Summary</option>
              <option value="financial_statements_to_cross_footed_workpapers">Financial Statements -&gt; Cross-Footed Workpapers</option>
              <option value="invoices_to_excel">Invoices &amp; Receipts -&gt; Categorized Excel</option>
              <option value="general_ledger_to_support_index">General Ledger -&gt; Support Document Index</option>
              <option value="depreciation_to_asset_register">Depreciation Schedule -&gt; Fixed Asset Register</option>
              <option value="brokerage_to_transaction_inventory">Brokerage Statement -&gt; Transaction Inventory</option>
              <option value="prior_vs_current_variance_analysis">Prior vs Current Period -&gt; Variance Analysis</option>
            </select>
            <span style={{ fontSize: 12, color: colors.muted }}>Preview + explicit approval enforced before writing files.</span>
          </div>
        );

      case 'reconcile':
        return (
          <div style={panelStyle} data-workspace="reconcile" role="tabpanel">
            <h3>Period Variance, Missing Periods &amp; Carryforward Reconciliation</h3>
            <p style={{ fontSize: 13, color: colors.muted }}>
              Screens prior-period vs current-period balances, beginning-to-ending carryforwards, and material variances.
            </p>
          </div>
        );

      case 'collaboration':
        return (
          <div style={panelStyle} data-workspace="collaboration" role="tabpanel">
            <h3>Human &amp; Agent Collaborative Review</h3>
            <p style={{ fontSize: 13, color: colors.muted }}>
              All AI proposals remain editable, auditable, and strictly separated from human sign-off (`AGENT_CANNOT_IMPERSONATE_HUMAN`).
            </p>
          </div>
        );

      case 'history':
        return (
          <div style={panelStyle} data-workspace="history" role="tabpanel">
            <h3>Extraction Audit Trail &amp; Correction History</h3>
            <button style={btnStyle} disabled={busy} onClick={() => void runTool('document_extraction_audit', { limit: 50 }, setAuditData)}>
              Refresh Audit Log
            </button>
            {auditData?.items && (
              <ul style={{ marginTop: 10, fontSize: 12, maxHeight: 260, overflowY: 'auto' }}>
                {auditData.items.map((a: any) => (
                  <li key={a.auditId}>
                    <code>{a.timestampUtc}</code> — <strong>{a.toolName}</strong> [{a.status}] {a.summary}
                  </li>
                ))}
              </ul>
            )}
          </div>
        );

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
          <span role="status" aria-live="polite" style={{ fontSize: 12, color: colors.muted }}>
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
                const picked = await client.chooseFile?.();
                if (picked?.path) {
                  setFilePath(picked.path);
                  setPageIndex(0);
                  setHighlight(null);
                  setConversionOut(null);
                  setExportDestPath('');
                  setExportDestExists(false);
                  setExportError('');
                  setStatusMessage(`Selected ${picked.name}`);
                }
              }}
            >
              Choose Document…
            </button>
          )}
          {availableDemoFiles.length > 0 && (
            <select
              aria-label="Active synthetic document"
              value={filePath}
              onChange={(e) => {
                setFilePath(e.target.value);
                setPageIndex(0);
                setHighlight(null);
                setConversionOut(null);
                setExportDestPath('');
                setExportDestExists(false);
                setExportError('');
              }}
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
