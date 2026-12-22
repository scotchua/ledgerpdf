import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  DEFAULT_PRODUCTION_PREFS,
  PRODUCTION_TABS,
  type ProductionHandoffItem,
  type ProductionPreferences,
  type ProductionTab,
  type ProductionTheme
} from '../../../shared/production'
import './DocumentProductionWorkspace.css'

interface SelectedFile {
  path: string
  name: string
  sha256: string
}

interface MarksDraft {
  headerLeft: string
  headerCenter: string
  headerRight: string
  footerLeft: string
  footerCenter: string
  footerRight: string
  watermarkText: string
  watermarkOpacity: number
  watermarkRotation: number
  batesPrefix: string
  batesStart: number
  batesDigits: number
  pageRange: string
  excludePages: string
  sectionTitle: string
  firstPageDifferent: boolean
}

const INITIAL_MARKS: MarksDraft = {
  headerLeft: '{section}',
  headerCenter: '',
  headerRight: '{date}',
  footerLeft: '{filename}',
  footerCenter: 'Page {page} of {total}',
  footerRight: '{bates}',
  watermarkText: '',
  watermarkOpacity: 0.16,
  watermarkRotation: 45,
  batesPrefix: 'LP-',
  batesStart: 1,
  batesDigits: 6,
  pageRange: '',
  excludePages: '',
  sectionTitle: 'Draft Deliverable',
  firstPageDifferent: false
}

const TAB_LABELS: Record<ProductionTab, string> = {
  optimize: '1. Optimize',
  pages: '2. Page Production',
  marks: '3. Marks & Bates',
  accessibility: '4. Accessibility',
  standards: '5. Standards & PDF/A',
  assembly: '6. Assembly & Portfolios',
  cleanup: '7. Scan Cleanup',
  workflows: '8. Batch Workflows'
}

export interface DocumentProductionWorkspaceProps {
  onClose: () => void
}

function fmtBytes(n: unknown): string {
  const num = Number(n ?? 0)
  if (!Number.isFinite(num) || num <= 0) return '0 B'
  if (num < 1024) return `${num} B`
  if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`
  return `${(num / (1024 * 1024)).toFixed(2)} MB`
}

export function DocumentProductionWorkspace({ onClose }: DocumentProductionWorkspaceProps): React.ReactElement {
  const closeBtnRef = useRef<HTMLButtonElement | null>(null)
  const [tab, setTab] = useState<ProductionTab>('optimize')
  const [prefs, setPrefs] = useState<ProductionPreferences>(DEFAULT_PRODUCTION_PREFS)
  const [source, setSource] = useState<SelectedFile | null>(null)
  const [batchFiles, setBatchFiles] = useState<SelectedFile[]>([])
  const [outputPath, setOutputPath] = useState<string>('')
  const [outputDir, setOutputDir] = useState<string>('')
  const [busy, setBusy] = useState(false)
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null)
  const [statusMsg, setStatusMsg] = useState<{ kind: 'ok' | 'error' | 'warn' | 'info'; text: string } | null>(null)
  const [lastResult, setLastResult] = useState<Record<string, unknown> | null>(null)

  // Tab 1: Optimize
  const [optProfile, setOptProfile] = useState('office')
  const [optCleanMeta, setOptCleanMeta] = useState(false)
  const [optDedupImages, setOptDedupImages] = useState(true)
  const [optJpegQ, setOptJpegQ] = useState(80)
  const [spaceData, setSpaceData] = useState<Record<string, unknown> | null>(null)

  // Tab 2: Page Production
  const [pageBoxes, setPageBoxes] = useState<Record<string, unknown> | null>(null)
  const [normSize, setNormSize] = useState('letter')
  const [cropMode, setCropMode] = useState('auto_whitespace')
  const [nupCount, setNupCount] = useState(2)
  const [bookletEdge, setBookletEdge] = useState('left')

  // Tab 3: Marks & Bates (with undo/redo stack!)
  const [marksHistory, setMarksHistory] = useState<MarksDraft[]>([INITIAL_MARKS])
  const [marksCursor, setMarksCursor] = useState(0)
  const marks = marksHistory[marksCursor] ?? INITIAL_MARKS
  const [marksPreviewPng, setMarksPreviewPng] = useState<string | null>(null)
  const [marksCollisions, setMarksCollisions] = useState<number>(0)

  // Tab 4: Accessibility
  const [a11yAudit, setA11yAudit] = useState<Record<string, unknown> | null>(null)
  const [a11yTree, setA11yTree] = useState<Record<string, unknown> | null>(null)
  const [a11yTitle, setA11yTitle] = useState('')
  const [a11yLang, setA11yLang] = useState('en-US')

  // Tab 5: Standards & PDF/A
  const [stdInfo, setStdInfo] = useState<Record<string, unknown> | null>(null)
  const [preflightProfile, setPreflightProfile] = useState('pdfa-2b')
  const [preflightRes, setPreflightRes] = useState<Record<string, unknown> | null>(null)
  const [pdfaLevel, setPdfaLevel] = useState<'1b' | '2b' | '3b'>('2b')

  // Tab 6: Assembly
  const [includeToc, setIncludeToc] = useState(true)
  const [includeIndex, setIncludeIndex] = useState(false)
  const [attachments, setAttachments] = useState<Record<string, unknown> | null>(null)

  // Tab 7: Scan Cleanup
  const [cleanupClassify, setCleanupClassify] = useState<Record<string, unknown> | null>(null)
  const [cleanupBlanks, setCleanupBlanks] = useState<Record<string, unknown> | null>(null)
  const [cleanupOpts, setCleanupOpts] = useState({
    removeBorder: false,
    reduceSpeckle: true,
    normalizeBackground: true,
    reduceBleedThrough: false,
    adaptiveBw: false,
    curvatureCorrect: false
  })
  const [cleanupPreview, setCleanupPreview] = useState<{ before: string; after: string; holePunches: number } | null>(null)
  const [confirmDestructive, setConfirmDestructive] = useState(false)

  // Tab 8: Workflows & Agent Handoffs
  const [workflows, setWorkflows] = useState<Array<{ id: string; name: string; description: string; steps?: unknown[] }>>([])
  const [selectedWorkflowId, setSelectedWorkflowId] = useState('optimize-financial-statements-email')
  const [wfDryRun, setWfDryRun] = useState(true)
  const [handoffs, setHandoffs] = useState<ProductionHandoffItem[]>([])

  // Initial load: preferences, workflows, handoff queue
  useEffect(() => {
    closeBtnRef.current?.focus()
    void window.wpt.productionPrefsGet().then((p) => {
      setPrefs(p)
      setOptProfile(p.recentProfile || 'office')
      setSelectedWorkflowId(p.recentWorkflow || 'optimize-financial-statements-email')
      setPreflightProfile(p.recentPreflight || 'pdfa-2b')
    }).catch(() => {})
    void window.wpt.productionInspect('production_workflows_list').then((r) => {
      if (r.ok && Array.isArray((r.result as { workflows?: unknown[] })?.workflows)) {
        setWorkflows((r.result as { workflows: Array<{ id: string; name: string; description: string; steps?: unknown[] }> }).workflows)
      }
    }).catch(() => {})
    void window.wpt.productionHandoffList().then(setHandoffs).catch(() => {})
  }, [])

  // Keyboard Escape handler owned by workspace
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape' && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault()
        e.stopPropagation()
        onClose()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [onClose])

  const updateTheme = useCallback(async (theme: ProductionTheme) => {
    const next = await window.wpt.productionPrefsSet({ theme })
    setPrefs(next)
  }, [])

  const updateMarks = useCallback((patch: Partial<MarksDraft>) => {
    setMarksHistory((prev) => {
      const base = prev.slice(0, marksCursor + 1)
      const current = base[base.length - 1] ?? INITIAL_MARKS
      return [...base, { ...current, ...patch }].slice(-40)
    })
    setMarksCursor((c) => Math.min(c + 1, 39))
  }, [marksCursor])

  const undoMarks = useCallback(() => setMarksCursor((c) => Math.max(0, c - 1)), [])
  const redoMarks = useCallback(() => setMarksCursor((c) => Math.min(marksHistory.length - 1, c + 1)), [marksHistory.length])

  const pickSource = useCallback(async () => {
    try {
      const chosen = await window.wpt.productionChooseFile()
      if (chosen) {
        setSource(chosen)
        setStatusMsg({ kind: 'info', text: `Loaded ${chosen.name} (SHA-256 ${chosen.sha256.slice(0, 12)}…)` })
      }
    } catch (e) {
      setStatusMsg({ kind: 'error', text: String(e) })
    }
  }, [])

  const pickBatchFiles = useCallback(async () => {
    try {
      const list = await window.wpt.productionChooseFiles()
      if (list.length) {
        setBatchFiles(list)
        if (!source) setSource(list[0])
        setStatusMsg({ kind: 'info', text: `Selected ${list.length} PDF file(s).` })
      }
    } catch (e) {
      setStatusMsg({ kind: 'error', text: String(e) })
    }
  }, [source])

  const pickOutput = useCallback(async (suggested = 'production-output.pdf') => {
    try {
      const res = await window.wpt.productionChooseSave({ suggestedName: suggested, sourcePath: source?.path })
      if (res) {
        setOutputPath(res.path)
        setStatusMsg({ kind: 'info', text: `Output set to ${res.name}` })
      }
    } catch (e) {
      setStatusMsg({ kind: 'error', text: String(e) })
    }
  }, [source])

  const pickDir = useCallback(async () => {
    try {
      const res = await window.wpt.productionChooseDir()
      if (res) {
        setOutputDir(res.path)
        setStatusMsg({ kind: 'info', text: `Output folder set to ${res.name}` })
      }
    } catch (e) {
      setStatusMsg({ kind: 'error', text: String(e) })
    }
  }, [])

  const runInspect = useCallback(async (op: string, args: Record<string, unknown>, onData: (d: Record<string, unknown>) => void) => {
    if (op !== 'production_workflows_list' && !source) {
      setStatusMsg({ kind: 'warn', text: 'Select a source PDF first.' })
      return
    }
    setBusy(true)
    setStatusMsg(null)
    try {
      const res = await window.wpt.productionInspect(op, { ...(source ? { path: source.path } : {}), ...args })
      if (!res.ok || !res.result) {
        setStatusMsg({ kind: 'error', text: res.error || `${op} failed.` })
        return
      }
      onData(res.result)
      setLastResult(res.result)
      setStatusMsg({ kind: 'ok', text: `Completed ${op}.` })
    } finally {
      setBusy(false)
    }
  }, [source])

  const runWrite = useCallback(async (op: string, args: Record<string, unknown>, needsDir = false) => {
    const targetOut = needsDir ? outputDir : outputPath
    if (!targetOut) {
      setStatusMsg({ kind: 'warn', text: needsDir ? 'Choose an output folder first.' : 'Choose a separate output PDF first.' })
      return
    }
    setBusy(true)
    setStatusMsg(null)
    const taskId = `task_${Date.now()}`
    setActiveTaskId(taskId)
    try {
      const payload = {
        ...args,
        ...(source && !args.input_paths ? { path: source.path, expected_sha256: source.sha256 } : {}),
        ...(needsDir ? { output_dir: targetOut } : { output: targetOut })
      }
      const prev = await window.wpt.productionPreview(op, payload)
      if (!prev.ok || !prev.result) {
        setStatusMsg({ kind: 'error', text: prev.error || 'Preview validation failed.' })
        return
      }
      const res = await window.wpt.productionExecute(op, { ...payload, previewId: prev.result.previewId }, taskId)
      if (!res.ok) {
        setStatusMsg({ kind: 'error', text: res.error || `${op} refused.` })
        return
      }
      setLastResult(res.result ?? null)
      setStatusMsg({ kind: 'ok', text: `Saved separate output from ${op}.` })
    } finally {
      setBusy(false)
      setActiveTaskId(null)
    }
  }, [source, outputPath, outputDir])

  const handleCancel = useCallback(async () => {
    if (!activeTaskId) return
    await window.wpt.productionCancel(activeTaskId)
    setStatusMsg({ kind: 'warn', text: 'Cancellation requested.' })
  }, [activeTaskId])

  const marksConfigPayload = useMemo(() => ({
    header_footer: {
      firstPageDifferent: marks.firstPageDifferent,
      header: { left: marks.headerLeft, center: marks.headerCenter, right: marks.headerRight },
      footer: { left: marks.footerLeft, center: marks.footerCenter, right: marks.footerRight }
    },
    ...(marks.watermarkText ? { watermark: { text: marks.watermarkText, opacity: marks.watermarkOpacity, rotation: marks.watermarkRotation } } : {}),
    ...(marks.batesPrefix ? { bates: { prefix: marks.batesPrefix, start: marks.batesStart, digits: marks.batesDigits, position: 'bottom_right' } } : {}),
    ...(marks.pageRange ? { page_range: marks.pageRange } : {}),
    ...(marks.excludePages ? { exclude_pages: marks.excludePages } : {}),
    section_title: marks.sectionTitle
  }), [marks])

  const resolveHandoff = useCallback(async (id: string, decision: 'approved' | 'rejected') => {
    setBusy(true)
    try {
      const res = await window.wpt.productionHandoffResolve(id, decision, decision === 'approved' ? 'Approved in desktop UI' : 'Rejected in desktop UI')
      const updated = await window.wpt.productionHandoffList()
      setHandoffs(updated)
      if (res.ok) {
        const dest = res.item?.destination || res.item?.outputPath || ''
        setStatusMsg({
          kind: decision === 'approved' ? 'ok' : 'warn',
          text: decision === 'approved'
            ? `Executed proposal ${id}${dest ? ` -> ${dest.split(/[/\\]/).pop()}` : ''}.`
            : `Rejected proposal ${id}.`
        })
      } else {
        setStatusMsg({ kind: 'error', text: res.error || `Proposal ${id} failed.` })
      }
    } finally {
      setBusy(false)
    }
  }, [])

  return (
    <div
      className="prod-ws-backdrop"
      data-theme={prefs.theme}
      role="dialog"
      aria-modal="true"
      aria-label="Document Production Platform"
    >
      <header className="prod-ws-header">
        <div>
          <h2 className="prod-ws-title">Document Production Platform</h2>
          <div className="prod-ws-sub">Local-only PDF optimization, page production, marks & Bates, accessibility, standards, assembly, cleanup & batch workflows</div>
        </div>
        <div className="prod-ws-header-actions">
          <label htmlFor="prod-theme-select" className="prod-ws-sub">Theme</label>
          <select
            id="prod-theme-select"
            aria-label="Workspace theme"
            value={prefs.theme}
            onChange={(e) => void updateTheme(e.target.value as ProductionTheme)}
          >
            <option value="dark">Dark</option>
            <option value="light">Light</option>
            <option value="high-contrast">High Contrast</option>
          </select>
          {busy && activeTaskId && (
            <button type="button" className="prod-btn prod-btn-danger" onClick={() => void handleCancel()}>Cancel Task</button>
          )}
          <button ref={closeBtnRef} type="button" className="prod-btn prod-ws-close" onClick={onClose}>Close (Esc)</button>
        </div>
      </header>

      <div className="prod-ws-filebar">
        <button type="button" className="prod-btn prod-pick-source" onClick={() => void pickSource()}>Choose Source PDF…</button>
        <button type="button" className="prod-btn" onClick={() => void pickBatchFiles()}>Choose Multiple PDFs…</button>
        <button type="button" className="prod-btn prod-pick-output" onClick={() => void pickOutput()}>Choose Separate Output PDF…</button>
        <button type="button" className="prod-btn prod-pick-dir" onClick={() => void pickDir()}>Choose Output Folder…</button>
        <span className="prod-ws-sub">
          Source: <strong>{source ? source.name : 'None'}</strong>
          {batchFiles.length > 0 ? ` (+${batchFiles.length} batch)` : ''} | Output: <strong>{outputPath ? outputPath.split(/[/\\]/).pop() : 'None'}</strong>
          {outputDir ? ` | Folder: ${outputDir.split(/[/\\]/).pop()}` : ''}
        </span>
      </div>

      <div className="prod-ws-body">
        <nav className="prod-ws-nav" role="tablist" aria-label="Production tools">
          {PRODUCTION_TABS.map((t) => (
            <button
              key={t}
              type="button"
              role="tab"
              aria-selected={tab === t}
              data-prod-tab={t}
              onClick={() => setTab(t)}
            >
              {TAB_LABELS[t]}
            </button>
          ))}
        </nav>

        <main className="prod-ws-main">
          {statusMsg && (
            <div
              role="status"
              aria-live="polite"
              className={`prod-banner ${
                statusMsg.kind === 'error' ? 'prod-banner-error'
                  : statusMsg.kind === 'ok' ? 'prod-banner-ok'
                    : statusMsg.kind === 'warn' ? 'prod-banner-warn' : ''
              }`}
            >
              {statusMsg.text}
            </div>
          )}

          {tab === 'optimize' && (
            <section className="prod-card" aria-label="Optimize PDF">
              <h3>Space-Usage Analyzer & Optimizer</h3>
              <div className="prod-grid">
                <div className="prod-field">
                  <label htmlFor="prod-opt-profile">Optimization Profile</label>
                  <select
                    id="prod-opt-profile"
                    value={optProfile}
                    onChange={(e) => {
                      setOptProfile(e.target.value)
                      void window.wpt.productionPrefsSet({ recentProfile: e.target.value }).then(setPrefs)
                    }}
                  >
                    <option value="smallest">Smallest File</option>
                    <option value="email">Email</option>
                    <option value="screen">Screen</option>
                    <option value="office">Office</option>
                    <option value="print">Print</option>
                    <option value="archive">Archive</option>
                  </select>
                </div>
                <div className="prod-field">
                  <label htmlFor="prod-jpeg-q">JPEG Quality ({optJpegQ})</label>
                  <input id="prod-jpeg-q" type="number" min={25} max={98} value={optJpegQ} onChange={(e) => setOptJpegQ(Number(e.target.value))} />
                </div>
              </div>
              <div className="prod-row">
                <label><input type="checkbox" checked={optDedupImages} onChange={(e) => setOptDedupImages(e.target.checked)} /> Deduplicate identical images</label>
                <label><input type="checkbox" checked={optCleanMeta} onChange={(e) => setOptCleanMeta(e.target.checked)} /> Clean metadata & thumbnails</label>
              </div>
              <div className="prod-row">
                <button type="button" className="prod-btn prod-run-space-audit" disabled={busy} onClick={() => void runInspect('production_space_analyze', {}, setSpaceData)}>
                  Analyze Space Usage
                </button>
                <button
                  type="button"
                  className="prod-btn prod-btn-primary prod-run-optimize"
                  disabled={busy}
                  onClick={() => void runWrite('production_optimize', {
                    profile: optProfile,
                    options: { deduplicateImages: optDedupImages, cleanMetadata: optCleanMeta, jpegQuality: optJpegQ }
                  })}
                >
                  Optimize Separate Copy
                </button>
              </div>
              {spaceData && (
                <table className="prod-table" aria-label="Space usage breakdown">
                  <tbody>
                    <tr><th>Total Bytes</th><td>{fmtBytes(spaceData.totalBytes)}</td></tr>
                    <tr><th>Pages</th><td>{String(spaceData.pageCount ?? '')}</td></tr>
                    <tr><th>Duplicate Images</th><td>{String(spaceData.duplicateImageGroups ?? 0)}</td></tr>
                    <tr><th>Unreachable Objects</th><td>{String(spaceData.unreachableObjectCount ?? 0)}</td></tr>
                    <tr><th>Signatures Present</th><td>{String(Boolean((spaceData.signatures as { present?: boolean })?.present))}</td></tr>
                  </tbody>
                </table>
              )}
            </section>
          )}

          {tab === 'pages' && (
            <section className="prod-card" aria-label="Page production">
              <h3>Page Boxes, Cropping, Normalization, Deskew & Imposition</h3>
              <div className="prod-grid">
                <div className="prod-field">
                  <label htmlFor="prod-norm-size">Normalize Page Size</label>
                  <select id="prod-norm-size" value={normSize} onChange={(e) => setNormSize(e.target.value)}>
                    <option value="letter">US Letter (8.5 × 11 in)</option>
                    <option value="legal">US Legal (8.5 × 14 in)</option>
                    <option value="a3">A3</option>
                    <option value="a4">A4</option>
                  </select>
                </div>
                <div className="prod-field">
                  <label htmlFor="prod-crop-mode">Crop Mode</label>
                  <select id="prod-crop-mode" value={cropMode} onChange={(e) => setCropMode(e.target.value)}>
                    <option value="auto_whitespace">Auto Whitespace Detection</option>
                    <option value="numeric">Numeric Margins (18pt)</option>
                  </select>
                </div>
                <div className="prod-field">
                  <label htmlFor="prod-nup">N-Up Per Sheet</label>
                  <select id="prod-nup" value={nupCount} onChange={(e) => setNupCount(Number(e.target.value))}>
                    <option value={2}>2-Up</option>
                    <option value={4}>4-Up</option>
                  </select>
                </div>
                <div className="prod-field">
                  <label htmlFor="prod-booklet">Booklet Binding Edge</label>
                  <select id="prod-booklet" value={bookletEdge} onChange={(e) => setBookletEdge(e.target.value)}>
                    <option value="left">Left Edge</option>
                    <option value="right">Right Edge</option>
                  </select>
                </div>
              </div>
              <div className="prod-row">
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runInspect('production_page_boxes_inspect', {}, setPageBoxes)}>Inspect Page Boxes</button>
                <button type="button" className="prod-btn prod-btn-primary" disabled={busy} onClick={() => void runWrite('production_crop_batch', { mode: cropMode, margins: { left: 18, right: 18, top: 18, bottom: 18 } })}>Crop Copy</button>
                <button type="button" className="prod-btn prod-btn-primary" disabled={busy} onClick={() => void runWrite('production_normalize', { target_size: normSize, scale_mode: 'fit' })}>Normalize Copy</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runWrite('production_deskew', {})}>Deskew Scan</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runWrite('production_impose_nup', { per_sheet: nupCount })}>{nupCount}-Up Layout</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runWrite('production_impose_booklet', { binding_edge: bookletEdge })}>Booklet</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runWrite('production_tile_poster', { scale: 2.0 })}>Poster Tile</button>
              </div>
              {pageBoxes && <pre className="prod-pre">{JSON.stringify(pageBoxes, null, 2)}</pre>}
            </section>
          )}

          {tab === 'marks' && (
            <section className="prod-card" aria-label="Headers, footers, watermarks and Bates">
              <div className="prod-row" style={{ justifyContent: 'space-between' }}>
                <h3 style={{ margin: 0 }}>Headers, Footers, Watermarks & Bates Designer</h3>
                <div className="prod-row" style={{ margin: 0 }}>
                  <button type="button" className="prod-btn" disabled={marksCursor === 0} onClick={undoMarks}>Undo</button>
                  <button type="button" className="prod-btn" disabled={marksCursor >= marksHistory.length - 1} onClick={redoMarks}>Redo</button>
                </div>
              </div>
              <div className="prod-grid">
                <div className="prod-field"><label htmlFor="mk-hl">Header Left</label><input id="mk-hl" type="text" value={marks.headerLeft} onChange={(e) => updateMarks({ headerLeft: e.target.value })} /></div>
                <div className="prod-field"><label htmlFor="mk-hc">Header Center</label><input id="mk-hc" type="text" value={marks.headerCenter} onChange={(e) => updateMarks({ headerCenter: e.target.value })} /></div>
                <div className="prod-field"><label htmlFor="mk-hr">Header Right</label><input id="mk-hr" type="text" value={marks.headerRight} onChange={(e) => updateMarks({ headerRight: e.target.value })} /></div>
                <div className="prod-field"><label htmlFor="mk-fl">Footer Left</label><input id="mk-fl" type="text" value={marks.footerLeft} onChange={(e) => updateMarks({ footerLeft: e.target.value })} /></div>
                <div className="prod-field"><label htmlFor="mk-fc">Footer Center</label><input id="mk-fc" type="text" value={marks.footerCenter} onChange={(e) => updateMarks({ footerCenter: e.target.value })} /></div>
                <div className="prod-field"><label htmlFor="mk-fr">Footer Right</label><input id="mk-fr" type="text" value={marks.footerRight} onChange={(e) => updateMarks({ footerRight: e.target.value })} /></div>
                <div className="prod-field"><label htmlFor="mk-wm">Watermark Text</label><input id="mk-wm" type="text" value={marks.watermarkText} placeholder="CONFIDENTIAL" onChange={(e) => updateMarks({ watermarkText: e.target.value })} /></div>
                <div className="prod-field"><label htmlFor="mk-bp">Bates Prefix</label><input id="mk-bp" type="text" value={marks.batesPrefix} onChange={(e) => updateMarks({ batesPrefix: e.target.value })} /></div>
                <div className="prod-field"><label htmlFor="mk-sec">Section Title</label><input id="mk-sec" type="text" value={marks.sectionTitle} onChange={(e) => updateMarks({ sectionTitle: e.target.value })} /></div>
              </div>
              <div className="prod-row">
                <label><input type="checkbox" checked={marks.firstPageDifferent} onChange={(e) => updateMarks({ firstPageDifferent: e.target.checked })} /> Different first page</label>
                <button
                  type="button"
                  className="prod-btn"
                  disabled={busy}
                  onClick={() => void runInspect('production_marks_preview', marksConfigPayload, (d) => {
                    setMarksPreviewPng(typeof d.previewPngBase64 === 'string' ? d.previewPngBase64 : null)
                    setMarksCollisions(Number(d.collisionCount ?? 0))
                  })}
                >
                  Live Preview & Collision Check
                </button>
                <button type="button" className="prod-btn prod-btn-primary" disabled={busy} onClick={() => void runWrite('production_marks_apply', marksConfigPayload)}>Apply Marks Copy</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runWrite('production_marks_remove', {})}>Remove Prior Marks</button>
              </div>
              {marksPreviewPng && (
                <div className="prod-preview-box">
                  <div className="prod-ws-sub">Collisions detected: <strong>{marksCollisions}</strong></div>
                  <img alt="Production marks preview" src={`data:image/png;base64,${marksPreviewPng}`} />
                </div>
              )}
            </section>
          )}

          {tab === 'accessibility' && (
            <section className="prod-card" aria-label="Accessibility audit and repair">
              <h3>Accessibility Audit, Structure Tree & Tagging Repair</h3>
              <div className="prod-banner prod-banner-warn" style={{ marginBottom: 10 }}>
                Honesty notice: Internal structure checks do <strong>not</strong> constitute PDF/UA compliance without an independent veraPDF pass.
              </div>
              <div className="prod-grid">
                <div className="prod-field"><label htmlFor="a11y-title">Document Title</label><input id="a11y-title" type="text" value={a11yTitle} onChange={(e) => setA11yTitle(e.target.value)} placeholder="Financial Statements" /></div>
                <div className="prod-field"><label htmlFor="a11y-lang">Language (BCP 47)</label><input id="a11y-lang" type="text" value={a11yLang} onChange={(e) => setA11yLang(e.target.value)} /></div>
              </div>
              <div className="prod-row">
                <button type="button" className="prod-btn prod-run-a11y-audit" disabled={busy} onClick={() => void runInspect('production_a11y_audit', {}, setA11yAudit)}>Run Audit</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runInspect('production_a11y_tree', {}, setA11yTree)}>Inspect Structure Tree</button>
                <button type="button" className="prod-btn prod-btn-primary" disabled={busy} onClick={() => void runWrite('production_a11y_repair', { title: a11yTitle || undefined, language: a11yLang })}>Repair & Tag Copy</button>
              </div>
              {a11yAudit && <pre className="prod-pre">{JSON.stringify(a11yAudit, null, 2)}</pre>}
              {a11yTree && <pre className="prod-pre">{JSON.stringify(a11yTree, null, 2)}</pre>}
            </section>
          )}

          {tab === 'standards' && (
            <section className="prod-card" aria-label="Standards and PDF/A">
              <h3>Standards Inspector, Preflight & PDF/A Export</h3>
              <div className="prod-grid">
                <div className="prod-field">
                  <label htmlFor="std-pf">Preflight Profile</label>
                  <select
                    id="std-pf"
                    value={preflightProfile}
                    onChange={(e) => {
                      setPreflightProfile(e.target.value)
                      void window.wpt.productionPrefsSet({ recentPreflight: e.target.value }).then(setPrefs)
                    }}
                  >
                    <option value="pdfa-2b">PDF/A-2b (ISO 19005-2)</option>
                    <option value="pdfa-1b">PDF/A-1b (ISO 19005-1)</option>
                    <option value="pdfa-3b">PDF/A-3b (ISO 19005-3)</option>
                    <option value="print-production">Print Production Preflight</option>
                    <option value="archival-accounting">Archival Accounting Workpaper</option>
                  </select>
                </div>
                <div className="prod-field">
                  <label htmlFor="std-pdfa">PDF/A Target</label>
                  <select id="std-pdfa" value={pdfaLevel} onChange={(e) => setPdfaLevel(e.target.value as '1b' | '2b' | '3b')}>
                    <option value="1b">PDF/A-1b</option>
                    <option value="2b">PDF/A-2b</option>
                    <option value="3b">PDF/A-3b</option>
                  </select>
                </div>
              </div>
              <div className="prod-row">
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runInspect('production_standards_inspect', {}, setStdInfo)}>Inspect Standards</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runInspect('production_preflight_profile', { profile: preflightProfile }, setPreflightRes)}>Run Preflight</button>
                <button type="button" className="prod-btn prod-btn-primary" disabled={busy} onClick={() => void runWrite('production_pdfa_convert', { profile: `pdfa-${pdfaLevel}` })}>Convert to PDF/A-{pdfaLevel}</button>
              </div>
              {stdInfo && <pre className="prod-pre">{JSON.stringify(stdInfo, null, 2)}</pre>}
              {preflightRes && <pre className="prod-pre">{JSON.stringify(preflightRes, null, 2)}</pre>}
            </section>
          )}

          {tab === 'assembly' && (
            <section className="prod-card" aria-label="Assembly and portfolios">
              <h3>Multi-Document Assembly, Attachments & Portfolios</h3>
              <div className="prod-row">
                <label><input type="checkbox" checked={includeToc} onChange={(e) => setIncludeToc(e.target.checked)} /> Include clickable Table of Contents</label>
                <label><input type="checkbox" checked={includeIndex} onChange={(e) => setIncludeIndex(e.target.checked)} /> Include printed Index</label>
              </div>
              <div className="prod-row">
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runInspect('production_attachments_inspect', {}, setAttachments)}>Inspect Attachments</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runWrite('production_attachments_extract', {}, true)}>Extract Attachments to Folder</button>
                <button type="button" className="prod-btn prod-btn-primary" disabled={busy || batchFiles.length === 0} onClick={() => void runWrite('production_assemble', {
                  items: batchFiles.map((f) => ({ kind: 'document', sourcePath: f.path })),
                  include_toc: includeToc,
                  include_index: includeIndex
                })}>Assemble Selected PDFs</button>
                <button type="button" className="prod-btn" disabled={busy || batchFiles.length === 0} onClick={() => void runWrite('production_portfolio_create', {
                  files: batchFiles.map((f) => ({ sourcePath: f.path, name: f.name }))
                })}>Create Portfolio</button>
              </div>
              {attachments && <pre className="prod-pre">{JSON.stringify(attachments, null, 2)}</pre>}
            </section>
          )}

          {tab === 'cleanup' && (
            <section className="prod-card" aria-label="Scan cleanup and restoration">
              <h3>Document Cleanup & Scan Restoration</h3>
              <div className="prod-row">
                <label><input type="checkbox" checked={cleanupOpts.removeBorder} onChange={(e) => setCleanupOpts((o) => ({ ...o, removeBorder: e.target.checked }))} /> Remove dark border</label>
                <label><input type="checkbox" checked={cleanupOpts.reduceSpeckle} onChange={(e) => setCleanupOpts((o) => ({ ...o, reduceSpeckle: e.target.checked }))} /> Reduce isolated specks</label>
                <label><input type="checkbox" checked={cleanupOpts.normalizeBackground} onChange={(e) => setCleanupOpts((o) => ({ ...o, normalizeBackground: e.target.checked }))} /> Normalize background</label>
                <label><input type="checkbox" checked={cleanupOpts.reduceBleedThrough} onChange={(e) => setCleanupOpts((o) => ({ ...o, reduceBleedThrough: e.target.checked }))} /> Reduce bleed-through</label>
                <label><input type="checkbox" checked={cleanupOpts.adaptiveBw} onChange={(e) => setCleanupOpts((o) => ({ ...o, adaptiveBw: e.target.checked }))} /> Adaptive B&W</label>
                <label><input type="checkbox" checked={cleanupOpts.curvatureCorrect} onChange={(e) => setCleanupOpts((o) => ({ ...o, curvatureCorrect: e.target.checked }))} /> Mild curvature fix</label>
              </div>
              <div className="prod-row">
                <label><input type="checkbox" checked={confirmDestructive} onChange={(e) => setConfirmDestructive(e.target.checked)} /> I confirm potentially destructive restoration changes (native-text pages are never rasterized)</label>
              </div>
              <div className="prod-row">
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runInspect('production_cleanup_classify', {}, setCleanupClassify)}>Classify Native vs Scanned</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runInspect('production_cleanup_blanks', {}, setCleanupBlanks)}>Detect Blank Pages</button>
                <button
                  type="button"
                  className="prod-btn prod-run-cleanup-preview"
                  disabled={busy}
                  onClick={() => void runInspect('production_cleanup_preview', { page_index: 0, options: cleanupOpts }, (d) => {
                    setCleanupPreview({
                      before: String(d.beforePngBase64 ?? ''),
                      after: String(d.afterPngBase64 ?? ''),
                      holePunches: Array.isArray(d.holePunchesDetected) ? d.holePunchesDetected.length : 0
                    })
                  })}
                >
                  Preview Before / After
                </button>
                <button
                  type="button"
                  className="prod-btn prod-btn-primary"
                  disabled={busy}
                  onClick={() => void runWrite('production_cleanup_apply', { options: cleanupOpts, confirm_destructive: confirmDestructive })}
                >
                  Apply Cleanup Copy
                </button>
              </div>
              {cleanupPreview && (
                <div className="prod-preview-pair">
                  <div className="prod-preview-box">
                    <div className="prod-ws-sub">Before</div>
                    <img alt="Scan before cleanup" src={`data:image/png;base64,${cleanupPreview.before}`} />
                  </div>
                  <div className="prod-preview-box">
                    <div className="prod-ws-sub">After (hole punches flagged: {cleanupPreview.holePunches})</div>
                    <img alt="Scan after cleanup" src={`data:image/png;base64,${cleanupPreview.after}`} />
                  </div>
                </div>
              )}
              {cleanupClassify && <pre className="prod-pre">{JSON.stringify(cleanupClassify, null, 2)}</pre>}
              {cleanupBlanks && <pre className="prod-pre">{JSON.stringify(cleanupBlanks, null, 2)}</pre>}
            </section>
          )}

          {tab === 'workflows' && (
            <section className="prod-card" aria-label="Batch workflows">
              <h3>Predefined Batch Workflows ({workflows.length})</h3>
              <div className="prod-wf-list" style={{ marginBottom: 12 }}>
                {workflows.map((wf) => (
                  <button
                    key={wf.id}
                    type="button"
                    className="prod-wf-card"
                    data-selected={selectedWorkflowId === wf.id}
                    onClick={() => {
                      setSelectedWorkflowId(wf.id)
                      void window.wpt.productionPrefsSet({ recentWorkflow: wf.id }).then(setPrefs)
                    }}
                  >
                    <div style={{ fontWeight: 700, fontSize: 12.5 }}>{wf.name}</div>
                    <div className="prod-ws-sub">{wf.description}</div>
                  </button>
                ))}
              </div>
              <div className="prod-row">
                <label><input type="checkbox" checked={wfDryRun} onChange={(e) => setWfDryRun(e.target.checked)} /> Dry-run preview only (write no files)</label>
                <button
                  type="button"
                  className="prod-btn prod-btn-primary"
                  disabled={busy || (batchFiles.length === 0 && !source)}
                  onClick={() => void runWrite('production_workflow_run', {
                    workflow_id: selectedWorkflowId,
                    input_paths: batchFiles.length > 0 ? batchFiles.map((f) => f.path) : (source ? [source.path] : []),
                    dry_run: wfDryRun
                  }, true)}
                >
                  {wfDryRun ? 'Run Dry-Run Plan' : 'Execute Workflow'}
                </button>
              </div>

              <h3 style={{ marginTop: 14 }}>Agent Handoff Queue ({handoffs.length})</h3>
              {handoffs.length === 0 ? (
                <div className="prod-ws-sub">No agent-proposed production operations waiting for approval.</div>
              ) : (
                <table className="prod-table" aria-label="Agent handoff proposals">
                  <thead><tr><th>ID</th><th>Operation</th><th>Files & Options</th><th>Reason & Losses</th><th>Status</th><th>Action</th></tr></thead>
                  <tbody>
                    {handoffs.map((h) => (
                      <tr key={h.id} data-handoff-id={h.id} data-handoff-status={h.status}>
                        <td className="prod-mono">{h.id}</td>
                        <td>{h.operation}</td>
                        <td className="prod-mono">
                          <div>In: {Object.keys(h.inputHashes ?? {}).map((p) => p.split(/[/\\]/).pop()).join(', ') || h.sourcePath.split(/[/\\]/).pop()}</div>
                          <div>Out: {(h.destination || h.outputPath).split(/[/\\]/).pop()}</div>
                          <div>Opts: {JSON.stringify(h.params)}</div>
                        </td>
                        <td>
                          <div>{h.reason}</div>
                          {h.potentialLosses?.length > 0 && (
                            <div className="prod-ws-sub">Losses: {h.potentialLosses.join(', ')}</div>
                          )}
                        </td>
                        <td>{h.status}</td>
                        <td>
                          {h.status === 'pending' && (
                            <>
                              <button type="button" className="prod-btn prod-btn-primary prod-handoff-approve" disabled={busy} onClick={() => void resolveHandoff(h.id, 'approved')}>Approve & Run</button>{' '}
                              <button type="button" className="prod-btn prod-btn-danger prod-handoff-reject" disabled={busy} onClick={() => void resolveHandoff(h.id, 'rejected')}>Reject</button>
                            </>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>
          )}

          {lastResult && (
            <section className="prod-card" aria-label="Latest operation output">
              <h3>Latest Operation Output</h3>
              <pre className="prod-pre">{JSON.stringify(lastResult, null, 2)}</pre>
            </section>
          )}
        </main>
      </div>
    </div>
  )
}
