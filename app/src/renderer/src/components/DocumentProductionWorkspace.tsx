import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { plainError } from '../../../shared/plain-errors'
import {
  DEFAULT_PRODUCTION_PREFS,
  PRODUCTION_TABS,
  type ProductionHandoffView,
  type ProductionPreferences,
  type ProductionPreviewToken,
  type ProductionTab,
  type ProductionTheme,
  type ProductionWriteOp
} from '../../../shared/production'
import {
  buildAssembleArgs,
  buildDesktopWritePayload,
  buildPortfolioArgs,
  buildPosterTileArgs,
  buildWorkflowRunArgs
} from '../../../shared/production-ui-payloads'
import './DocumentProductionWorkspace.css'
import type { BinderPageOriginal } from '../edit-copy-original'

function cleanProdError(err: unknown): string {
  const raw = err instanceof Error ? err.message : String(err)
  return raw.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '').trim() || 'Could not open this PDF.'
}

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
  footerRight: '',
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

const OPTIMIZE_PROFILE_DEFAULTS: Record<string, { jpegQuality: number | null; cleanMetadata: boolean; dedupImages: boolean }> = {
  smallest: { jpegQuality: 52, cleanMetadata: true, dedupImages: true },
  email: { jpegQuality: 68, cleanMetadata: false, dedupImages: true },
  screen: { jpegQuality: 72, cleanMetadata: false, dedupImages: true },
  office: { jpegQuality: 82, cleanMetadata: false, dedupImages: true },
  print: { jpegQuality: 92, cleanMetadata: false, dedupImages: true },
  archive: { jpegQuality: null, cleanMetadata: false, dedupImages: true }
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
  binderPage?: BinderPageOriginal | null
  onClose: () => void
}

function fmtBytes(n: unknown): string {
  const num = Number(n ?? 0)
  if (!Number.isFinite(num) || num <= 0) return '0 B'
  if (num < 1024) return `${num} B`
  if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`
  return `${(num / (1024 * 1024)).toFixed(2)} MB`
}

function ResultSummaryCard({ title, data }: { title: string; data: Record<string, unknown> }): React.ReactElement {
  const rows: Array<[string, string]> = []
  if (typeof data.pageCount === 'number') rows.push(['Pages', String(data.pageCount)])
  if (typeof data.isTagged === 'boolean') rows.push(['Tagged', data.isTagged ? 'Yes' : 'No'])
  const prov = data.provenance && typeof data.provenance === 'object' ? (data.provenance as Record<string, unknown>) : null
  if (prov && Array.isArray(prov.ocrSkippedPages) && prov.ocrSkippedPages.length > 0) {
    const skippedStr = (prov.ocrSkippedPages as Array<{ page?: number; reason?: string }>)
      .map((s) => `p.${s.page ?? '?'} (${s.reason ?? 'skipped'})`)
      .join(', ')
    rows.push(['OCR skipped', skippedStr])
  }
  if (typeof data.errorCount === 'number') rows.push(['Errors', String(data.errorCount)])
  if (typeof data.warningCount === 'number') rows.push(['Warnings', String(data.warningCount)])
  if (typeof data.imagesWithoutAlt === 'number') rows.push(['Images Missing Alt Text', String(data.imagesWithoutAlt)])
  if (typeof data.linksWithoutDescription === 'number') rows.push(['Links Missing Description', String(data.linksWithoutDescription)])
  if (typeof data.widgetsWithoutTooltip === 'number') rows.push(['Fields Missing Tooltip', String(data.widgetsWithoutTooltip)])
  if (typeof data.pdfVersion === 'string') rows.push(['PDF Version', data.pdfVersion])
  if (typeof data.passedStructuralRules === 'boolean') rows.push(['Preflight Passed', data.passedStructuralRules ? 'Yes' : 'No'])
  else if (typeof data.passed === 'boolean') rows.push(['Preflight Passed', data.passed ? 'Yes' : 'No'])
  if (typeof data.count === 'number') rows.push(['Count', String(data.count)])
  if (Array.isArray(data.blankPages)) rows.push(['Blank Pages', data.blankPages.length ? data.blankPages.join(', ') : 'None'])
  if (Array.isArray(data.nearBlankPages) && data.nearBlankPages.length) rows.push(['Near-Blank (Review)', data.nearBlankPages.join(', ')])
  if (Array.isArray(data.pages) && title.toLowerCase().includes('classification')) {
    const counts: Record<string, number> = {}
    for (const pg of data.pages as Array<{ classification?: string }>) {
      const k = pg.classification || 'unknown'
      counts[k] = (counts[k] ?? 0) + 1
    }
    rows.push(['Page Types', Object.entries(counts).map(([k, v]) => `${k}: ${v}`).join(', ')])
  }
  if (typeof data.pdfUaCompliant === 'boolean') {
    rows.push(['PDF/UA Compliant', data.pdfUaCompliant ? 'Yes (verified by veraPDF)' : 'No (requires independent veraPDF pass)'])
  }
  const findings = Array.isArray(data.findings) ? (data.findings as Array<{ severity?: string; code?: string; message?: string; page?: number | null }>) : []
  const attachmentsList = Array.isArray(data.attachments) ? (data.attachments as Array<{ name?: string }>) : []
  return (
    <div style={{ marginTop: 10 }}>
      <div className="prod-ws-sub" style={{ fontWeight: 700, marginBottom: 4 }}>{title}</div>
      {rows.length > 0 && (
        <table className="prod-table" aria-label={title}>
          <tbody>
            {rows.map(([k, v]) => <tr key={k}><th>{k}</th><td>{v}</td></tr>)}
          </tbody>
        </table>
      )}
      {attachmentsList.length > 0 && (
        <ul className="prod-ws-sub" style={{ margin: '6px 0' }}>
          {attachmentsList.map((a, i) => <li key={i}>{a.name || `Attachment ${i + 1}`}</li>)}
        </ul>
      )}
      {findings.length > 0 && (
        <ul className="prod-ws-sub" style={{ margin: '6px 0' }}>
          {findings.slice(0, 12).map((f, i) => (
            <li key={i}>
              <strong>{(f.severity || 'info').toUpperCase()}</strong>
              {f.page ? ` (p.${f.page})` : ''}: {f.message || f.code}
            </li>
          ))}
          {findings.length > 12 && <li>…and {findings.length - 12} more finding(s) in technical JSON below.</li>}
        </ul>
      )}
      <details style={{ marginTop: 6 }}>
        <summary className="prod-ws-sub" style={{ cursor: 'pointer' }}>Technical JSON details</summary>
        <pre className="prod-pre">{JSON.stringify(data, null, 2)}</pre>
      </details>
    </div>
  )
}

export function DocumentProductionWorkspace({ binderPage = null, onClose }: DocumentProductionWorkspaceProps): React.ReactElement {
  const closeBtnRef = useRef<HTMLButtonElement | null>(null)
  const choiceSeqRef = useRef(0)
  const initialBinderPageRef = useRef(binderPage)
  // A canceled picker leaves the binder page to open after all.
  const [openAgain, setOpenAgain] = useState(0)
  const [tab, setTab] = useState<ProductionTab>('optimize')
  const [prefs, setPrefs] = useState<ProductionPreferences>(DEFAULT_PRODUCTION_PREFS)
  const [source, setSource] = useState<SelectedFile | null>(null)
  const sourceRef = useRef(source)
  const [batchFiles, setBatchFiles] = useState<SelectedFile[]>([])
  const [outputPath, setOutputPath] = useState<string>('')
  const [outputDir, setOutputDir] = useState<string>('')
  const [busy, setBusy] = useState(false)
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null)
  type StatusMessage = { kind: 'ok' | 'error' | 'warn' | 'info'; text: string }
  const [statusMsg, setStatusMsg] = useState<StatusMessage | null>(null)
  const [writeStatus, setWriteStatus] = useState<StatusMessage | null>(null)
  const [lastResult, setLastResult] = useState<Record<string, unknown> | null>(null)

  // Tab 1: Optimize (A9/C4: follow selected profile defaults cleanly!)
  const [optProfile, setOptProfile] = useState('office')
  const [optCleanMeta, setOptCleanMeta] = useState(false)
  const [optDedupImages, setOptDedupImages] = useState(true)
  const [optJpegQ, setOptJpegQ] = useState<number | null>(82)
  const [optJpegOverridden, setOptJpegOverridden] = useState(false)
  const [spaceData, setSpaceData] = useState<Record<string, unknown> | null>(null)

  // Tab 2: Page Production (C6: configurable N-up & poster cols/rows)
  const [pageBoxes, setPageBoxes] = useState<Record<string, unknown> | null>(null)
  const [normSize, setNormSize] = useState('letter')
  const [cropMode, setCropMode] = useState('auto_whitespace')
  const [nupCount, setNupCount] = useState(2)
  const [bookletEdge, setBookletEdge] = useState('left')
  const [posterCols, setPosterCols] = useState(2)
  const [posterRows, setPosterRows] = useState(2)

  // Tab 3: Marks & Bates (with undo/redo stack & replace toggle!)
  const [marksHistory, setMarksHistory] = useState<MarksDraft[]>([INITIAL_MARKS])
  const [marksCursor, setMarksCursor] = useState(0)
  const marks = marksHistory[marksCursor] ?? INITIAL_MARKS
  const [marksPreviewPng, setMarksPreviewPng] = useState<string | null>(null)
  const [marksCollisions, setMarksCollisions] = useState<number>(0)
  const [replaceExistingMarks, setReplaceExistingMarks] = useState(true)

  // Tab 4: Accessibility
  const [a11yAudit, setA11yAudit] = useState<Record<string, unknown> | null>(null)
  const [a11yTree, setA11yTree] = useState<Record<string, unknown> | null>(null)
  const [a11yTitle, setA11yTitle] = useState('')
  const [a11yLang, setA11yLang] = useState('en-US')

  // Tab 5: Standards & PDF/A
  const [stdInfo, setStdInfo] = useState<Record<string, unknown> | null>(null)
  const [preflightProfile, setPreflightProfile] = useState('pdfa-2b')
  const [preflightRes, setPreflightRes] = useState<Record<string, unknown> | null>(null)
  const [pdfaLevel, setPdfaLevel] = useState<'2b'>('2b')

  // Tab 6: Assembly
  const [includeToc, setIncludeToc] = useState(true)
  const [includeIndex, setIncludeIndex] = useState(false)
  const [attachments, setAttachments] = useState<Record<string, unknown> | null>(null)

  // Tab 7: Scan Cleanup
  const [cleanupClassify, setCleanupClassify] = useState<Record<string, unknown> | null>(null)
  const [cleanupBlanks, setCleanupBlanks] = useState<Record<string, unknown> | null>(null)
  const [cleanupOpts, setCleanupOpts] = useState({
    removeBorder: false,
    reduceSpeckle: false,
    normalizeBackground: true,
    reduceBleedThrough: false,
    adaptiveBw: false
  })
  const [cleanupPreview, setCleanupPreview] = useState<{ before: string; after: string; holePunches: number } | null>(null)
  const [confirmDestructive, setConfirmDestructive] = useState(false)

  // Tab 8: Workflows & Agent Handoffs
  const [workflows, setWorkflows] = useState<Array<{ id: string; name: string; description: string; steps?: unknown[] }>>([])
  const [selectedWorkflowId, setSelectedWorkflowId] = useState('optimize-financial-statements-email')
  const [wfDryRun, setWfDryRun] = useState(true)
  const [wfEngagementName, setWfEngagementName] = useState('Engagement')
  const [stoppingTask, setStoppingTask] = useState(false)
  const [timedOutWorkflow, setTimedOutWorkflow] = useState<{
    payload: Record<string, unknown>
    source: SelectedFile | null
    files: string
  } | null>(null)
  const [handoffs, setHandoffs] = useState<ProductionHandoffView[]>([])
  const [queueError, setQueueError] = useState<string | null>(null)
  const [handoffConfirmations, setHandoffConfirmations] = useState<Record<string, boolean>>({})
  const [pendingConfirm, setPendingConfirm] = useState<{
    op: ProductionWriteOp
    payload: Record<string, unknown>
    token: ProductionPreviewToken
    taskId: string
    source: SelectedFile | null
  } | null>(null)

  const selectSource = useCallback((file: SelectedFile) => {
    sourceRef.current = file
    setSource(file)
    setLastResult(null)
    setSpaceData(null)
    setPageBoxes(null)
    setMarksPreviewPng(null)
    setMarksCollisions(0)
    setA11yAudit(null)
    setA11yTree(null)
    setStdInfo(null)
    setPreflightRes(null)
    setAttachments(null)
    setCleanupClassify(null)
    setCleanupBlanks(null)
    setCleanupPreview(null)
    setPendingConfirm(null)
  }, [])

  const refreshHandoffs = useCallback(async () => {
    try {
      const list = await window.wpt.productionHandoffList()
      setHandoffs(list)
      setQueueError(null)
    } catch (err) {
      setQueueError(err instanceof Error ? err.message : String(err))
    }
  }, [])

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
    void refreshHandoffs()
  }, [refreshHandoffs])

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

  useEffect(() => {
    const initial = initialBinderPageRef.current
    if (!initial) return
    if (!initial.available) {
      setStatusMsg({ kind: 'info', text: initial.reason })
      return
    }
    const seq = ++choiceSeqRef.current
    void (async () => {
      try {
        const opened = await window.wpt.productionOpenOriginal(initial.request)
        if (seq !== choiceSeqRef.current) return
        selectSource(opened)
        setStatusMsg({ kind: 'info', text: `Loaded ${opened.name} (SHA-256 ${opened.sha256.slice(0, 12)}…)` })
      } catch (e) {
        if (seq === choiceSeqRef.current) setStatusMsg({ kind: 'info', text: cleanProdError(e) })
      }
    })()
    return () => {
      choiceSeqRef.current += 1
    }
  }, [openAgain, selectSource])

  const pickSource = useCallback(async () => {
    const seq = ++choiceSeqRef.current
    try {
      const chosen = await window.wpt.productionChooseFile()
      if (seq !== choiceSeqRef.current) return
      if (!chosen) {
        if (!sourceRef.current) setOpenAgain(n => n + 1)
        return
      }
      selectSource(chosen)
      setStatusMsg({ kind: 'info', text: `Loaded ${chosen.name} (SHA-256 ${chosen.sha256.slice(0, 12)}…)` })
    } catch (e) {
      if (seq === choiceSeqRef.current) setStatusMsg({ kind: 'error', text: cleanProdError(e) })
    }
  }, [selectSource])

  const pickBatchFiles = useCallback(async () => {
    const seq = ++choiceSeqRef.current
    try {
      const list = await window.wpt.productionChooseFiles()
      if (seq !== choiceSeqRef.current) return
      if (!list.length) {
        if (!sourceRef.current) setOpenAgain(n => n + 1)
        return
      }
      setBatchFiles(list)
      if (!sourceRef.current) selectSource(list[0])
      setStatusMsg({ kind: 'info', text: `Selected ${list.length} PDF file(s).` })
    } catch (e) {
      if (seq === choiceSeqRef.current) setStatusMsg({ kind: 'error', text: cleanProdError(e) })
    }
  }, [selectSource])

  const pickOutput = useCallback(async (suggested = 'production-output.pdf') => {
    try {
      const res = await window.wpt.productionChooseSave({ suggestedName: suggested, sourcePath: source?.path })
      if (res) {
        setOutputPath(res.path)
        setStatusMsg({ kind: 'info', text: `Output set to ${res.name}` })
      }
    } catch (e) {
      setStatusMsg({ kind: 'error', text: plainError(e, 'LedgerPDF could not finish that step. Try again.') })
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
      setStatusMsg({ kind: 'error', text: plainError(e, 'LedgerPDF could not finish that step. Try again.') })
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
      if (sourceRef.current !== source) return
      if (!res.ok || !res.result) {
        setStatusMsg({ kind: 'error', text: res.error || `${op} failed.` })
        return
      }
      onData(res.result)
      setLastResult(res.result)
      setStatusMsg({ kind: 'ok', text: `Completed ${op}.` })
    } catch (e) {
      if (sourceRef.current === source) setStatusMsg({ kind: 'error', text: cleanProdError(e) })
    } finally {
      setBusy(false)
    }
  }, [source])

  const executeConfirmedWrite = useCallback(async (
    op: ProductionWriteOp,
    payload: Record<string, unknown>,
    previewId: string,
    taskId: string,
    confirmLosses: boolean,
    requestedSource: SelectedFile | null
  ) => {
    const batch = payload.input_paths ?? payload.items
    const paths = Array.isArray(batch)
      ? batch.map(item => typeof item === 'string' ? item : item?.sourcePath)
      : [payload.path ?? requestedSource?.path]
    const files = paths.filter((file): file is string => typeof file === 'string')
      .map(file => file.split(/[/\\]/).pop()).join(', ')
    const report = ({ kind, text }: StatusMessage): void => {
      setWriteStatus({ kind, text: files ? `${text} (${files})` : text })
    }
    const reportFailure = (text: string): void => {
      if (op === 'production_workflow_run' && /timed out/i.test(text)) {
        setTimedOutWorkflow({ payload, source: requestedSource, files })
        report({ kind: 'warn', text: `${text} You can resume from the saved checkpoint.` })
      } else {
        report({ kind: 'error', text })
      }
    }
    setStatusMsg(null)
    setWriteStatus(null)
    setBusy(true)
    setActiveTaskId(taskId)
    setPendingConfirm(null)
    try {
      const res = await window.wpt.productionExecute(
        op,
        { ...payload, previewId, ...(confirmLosses ? { confirmLosses: true } : {}) },
        taskId
      )
      if (!res.ok) {
        reportFailure(res.error || `${op} refused.`)
        return
      }
      if (op === 'production_workflow_run') {
        setTimedOutWorkflow(previous => previous &&
          previous.payload.workflow_id === payload.workflow_id &&
          previous.payload.output_dir === payload.output_dir &&
          JSON.stringify(previous.payload.input_paths) === JSON.stringify(payload.input_paths) ? null : previous)
      }
      if (sourceRef.current === requestedSource) setLastResult(res.result ?? null)
      const outObj = res.result as Record<string, unknown> | undefined
      // C7: Never show green success for dry runs, failed/partial workflows, or failed PDF/A structural checks!
      if (outObj && outObj.dryRun === true) {
        const plan = Array.isArray(outObj.plan) ? (outObj.plan as Array<{ input?: string; conditionMet?: boolean }>) : []
        const met = plan.filter((p) => p.conditionMet !== false).length
        report({ kind: 'info', text: `Dry-run plan ready for ${plan.length} file(s) (${met} matching condition); no files were written.` })
        return
      }
      if (outObj && outObj.structuralChecksPassed === false) {
        report({ kind: 'warn', text: `Saved PDF/A output, but structural checks failed.` })
        return
      }
      if (outObj && typeof outObj.runStatus === 'string') {
        const failedList = Array.isArray(outObj.failedFiles) ? outObj.failedFiles.join(', ') : ''
        const writtenCount = Array.isArray(outObj.writtenFiles) ? outObj.writtenFiles.length : 0
        const totalJob = typeof outObj.totalJobFiles === 'number' ? outObj.totalJobFiles : null
        const totalDone = typeof outObj.totalCompletedFiles === 'number' ? outObj.totalCompletedFiles : null
        const ckptSaved = outObj.checkpointSaved === true
        if (outObj.cancelled === true) {
          report({ kind: 'warn', text: `Cancelled ${op}. Written: ${writtenCount}.` })
          return
        }
        if (outObj.runStatus === 'paused') {
          const progNote = totalDone !== null && totalJob !== null ? ` (${totalDone} of ${totalJob} completed)` : ''
          const savedNote = ckptSaved ? ' Progress was saved to checkpoint.' : ' No progress was saved.'
          report({ kind: 'warn', text: `paused: ${op}${progNote}.${savedNote}` })
          return
        }
        if (outObj.runStatus === 'nothing to do') {
          report({ kind: 'info', text: `nothing to do: ${op} skipped all files (0 file(s) written).` })
          return
        }
        if (outObj.runStatus === 'failed') {
          report({ kind: 'error', text: `failed: ${op} failed for all files${failedList ? ` (${failedList})` : ''}. Written: ${writtenCount}.` })
          return
        }
        if (outObj.runStatus === 'partly done') {
          report({ kind: 'warn', text: `partly done: ${writtenCount} file(s) written; failed: ${failedList || 'unknown'}.` })
          return
        }
        const totSuffix = totalDone !== null && totalJob !== null && totalJob > writtenCount ? ` (${totalDone} of ${totalJob} total job files complete)` : ''
        report({ kind: 'ok', text: `done: ${op} completed (${writtenCount} file(s) written)${totSuffix}.` })
        return
      }
      report({ kind: 'ok', text: `done: Saved separate output from ${op}.` })
    } catch (e) {
      reportFailure(cleanProdError(e))
    } finally {
      setBusy(false)
      setActiveTaskId(null)
    }
  }, [])

  const runWrite = useCallback(async (
    op: ProductionWriteOp, args: Record<string, unknown>, needsDir = false,
    prepared?: { source: SelectedFile | null }
  ) => {
    const targetOut = prepared ? args.output_dir : needsDir ? outputDir : outputPath
    if (!targetOut) {
      setStatusMsg({ kind: 'warn', text: needsDir ? 'Choose an output folder first.' : 'Choose a separate output PDF first.' })
      return
    }
    setBusy(true)
    setStatusMsg(null)
    setWriteStatus(null)
    setPendingConfirm(null)
    const taskId = `task_${Date.now()}`
    setActiveTaskId(taskId)
    try {
      const requestedSource = prepared ? prepared.source : source
      const payload = prepared ? args : buildDesktopWritePayload(op, args, { source, outputPath, outputDir }, needsDir)
      const prev = await window.wpt.productionPreview(op, payload, taskId)
      if (sourceRef.current !== source) return
      if (!prev.ok || !prev.result) {
        setStatusMsg({ kind: 'error', text: prev.error || 'Preview validation failed.' })
        return
      }
      // S6/E1: Always show real losses, warnings, step errors, or unfinished checkpoint choice before writing!
      if (
        (prev.result.potentialLosses?.length ?? 0) > 0 ||
        (prev.result.warnings?.length ?? 0) > 0 ||
        (prev.result.stepErrors?.length ?? 0) > 0 ||
        Boolean(prev.result.existingJobCheckpoint)
      ) {
        setPendingConfirm({ op, payload, token: prev.result, taskId, source: requestedSource })
        setStatusMsg({
          kind: 'warn',
          text: prev.result.existingJobCheckpoint
            ? 'Unfinished checkpoint found for this job — choose Resume or Start over.'
            : `Review ${prev.result.potentialLosses.length} reported content loss(es) and ${prev.result.warnings?.length ?? 0} warning(s) before writing.`
        })
        return
      }
      await executeConfirmedWrite(op, payload, prev.result.previewId, taskId, false, requestedSource)
    } catch (e) {
      if (sourceRef.current === source) setStatusMsg({ kind: 'error', text: cleanProdError(e) })
    } finally {
      setBusy(false)
      setActiveTaskId(null)
    }
  }, [source, outputPath, outputDir, executeConfirmedWrite])

  const handleCancel = useCallback(async () => {
    if (!activeTaskId || stoppingTask) return
    setStoppingTask(true)
    setStatusMsg({ kind: 'warn', text: 'Stopping…' })
    try {
      const res = (await window.wpt.productionCancel(activeTaskId)) as {
        ok?: boolean
        cancelled?: boolean
        stopped?: boolean
        alreadyFinished?: boolean
        forcedStop?: boolean
        leftoverFiles?: string[]
        message?: string
      }
      if (res && res.alreadyFinished) {
        setStatusMsg({ kind: 'info', text: res.message || 'Operation finished before cancel took effect.' })
      } else if (res && res.forcedStop) {
        setStatusMsg({ kind: 'warn', text: res.message || 'Operation was forced to stop; check output folder for leftover files.' })
      } else if (res && res.stopped === true && res.cancelled === true) {
        setStatusMsg({ kind: 'warn', text: 'Cancelled.' })
      } else {
        setStatusMsg({ kind: 'warn', text: 'Stop requested; waiting for task to finish.' })
      }
    } finally {
      setStoppingTask(false)
    }
  }, [activeTaskId, stoppingTask])

  const marksConfigPayload = useMemo(() => ({
    header_footer: {
      firstPageDifferent: marks.firstPageDifferent,
      header: { left: marks.headerLeft, center: marks.headerCenter, right: marks.headerRight },
      footer: { left: marks.footerLeft, center: marks.footerCenter, right: marks.footerRight }
    },
    ...(marks.watermarkText ? { watermark: { kind: 'text', text: marks.watermarkText, opacity: marks.watermarkOpacity, rotation: marks.watermarkRotation } } : {}),
    ...(marks.batesPrefix ? { bates: { prefix: marks.batesPrefix, start: marks.batesStart, digits: marks.batesDigits, position: 'bottom_right' } } : {}),
    ...(marks.pageRange ? { page_range: marks.pageRange } : {}),
    ...(marks.excludePages ? { exclude_pages: marks.excludePages } : {}),
    section_title: marks.sectionTitle
  }), [marks])

  const marksApplyPayload = useMemo(() => ({
    ...marksConfigPayload,
    ...(replaceExistingMarks ? { replace_existing_mark_id: '*' } : {})
  }), [marksConfigPayload, replaceExistingMarks])

  const resolveHandoff = useCallback(async (
    id: string,
    decision: 'approved' | 'rejected' | 'dismiss',
    approvalDigest?: string,
    confirmations?: { confirm_destructive?: boolean }
  ) => {
    setBusy(true)
    try {
      const noteText = decision === 'approved'
        ? 'Approved in desktop UI'
        : decision === 'dismiss'
          ? 'Dismissed interrupted proposal in desktop UI'
          : 'Rejected in desktop UI'
      const res = await window.wpt.productionHandoffResolve(
        id,
        decision,
        noteText,
        approvalDigest,
        confirmations
      )
      await refreshHandoffs()
      if (res.ok) {
        const dest = res.item?.destination || res.item?.outputPath || ''
        if (decision === 'dismiss') {
          setStatusMsg({ kind: 'info', text: `Dismissed interrupted proposal ${id}. Check output folder before re-running.` })
        } else if (decision === 'approved') {
          const itemStatus = res.item?.status
          if (itemStatus === 'partly_done') {
            setStatusMsg({ kind: 'warn', text: `partly done: ${res.item?.resolutionNote || id}` })
          } else {
            setStatusMsg({ kind: 'ok', text: `done: Executed proposal ${id}${dest ? ` -> ${dest.split(/[/\\]/).pop()}` : ''}.` })
          }
        } else {
          setStatusMsg({ kind: 'warn', text: `Rejected proposal ${id}.` })
        }
      } else {
        setStatusMsg({ kind: 'error', text: res.error || `failed: Proposal ${id} failed.` })
      }
    } finally {
      setBusy(false)
    }
  }, [refreshHandoffs])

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
            <button type="button" className="prod-btn prod-btn-danger" disabled={stoppingTask} onClick={() => void handleCancel()}>
              {stoppingTask ? 'Stopping…' : 'Cancel Task'}
            </button>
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
          {[statusMsg, writeStatus].map((message, index) => message && (
            <div
              key={index}
              role="status"
              aria-live="polite"
              className={`prod-banner ${
                message.kind === 'error' ? 'prod-banner-error'
                  : message.kind === 'ok' ? 'prod-banner-ok'
                    : message.kind === 'warn' ? 'prod-banner-warn' : ''
              }`}
            >
              {message.text}
            </div>
          ))}

          {pendingConfirm && (
            <section className="prod-card prod-banner-warn" data-prod-loss-confirm="true" aria-label="Confirm content losses before writing">
              <h3>Confirm Write — Reported Content Changes</h3>
              <div className="prod-ws-sub">Operation: <strong>{pendingConfirm.op}</strong> | Destination: <strong>{pendingConfirm.token.destination.split(/[/\\]/).pop()}</strong></div>
              {pendingConfirm.token.checkpointPath && (
                <div className="prod-ws-sub">Checkpoint: <code>{pendingConfirm.token.checkpointPath}</code></div>
              )}
              {pendingConfirm.token.willChange.length > 0 && (
                <ul className="prod-ws-sub">{pendingConfirm.token.willChange.map((w, i) => <li key={i}>{w}</li>)}</ul>
              )}
              {pendingConfirm.token.potentialLosses.length > 0 && (
                <div>
                  <strong>Content losses detected by dry-run:</strong>
                  <ul>{pendingConfirm.token.potentialLosses.map((l, i) => <li key={i}>{l}</li>)}</ul>
                </div>
              )}
              {(pendingConfirm.token.warnings?.length ?? 0) > 0 && (
                <div>
                  <strong>Warnings:</strong>
                  <ul>{pendingConfirm.token.warnings!.map((w, i) => <li key={i}>{w}</li>)}</ul>
                </div>
              )}
              {(pendingConfirm.token.stepErrors?.length ?? 0) > 0 && (
                <div style={{ color: '#c0392b' }}>
                  <strong>Step errors:</strong>
                  <ul>{pendingConfirm.token.stepErrors!.map((se, i) => <li key={i}>{se}</li>)}</ul>
                </div>
              )}
              {pendingConfirm.token.existingJobCheckpoint && (
                <div className="prod-ws-sub" data-existing-checkpoint="true">
                  {pendingConfirm.token.existingJobCheckpoint.corrupt ? (
                    <><strong>Damaged checkpoint found:</strong> {pendingConfirm.token.existingJobCheckpoint.error || 'The saved checkpoint cannot be resumed.'} Choose Start over to reset it.</>
                  ) : (
                    <><strong>Unfinished checkpoint found:</strong> {pendingConfirm.token.existingJobCheckpoint.completedCount} of {pendingConfirm.token.existingJobCheckpoint.totalInputs} file(s) completed earlier. Choose Resume or Start over.</>
                  )}
                </div>
              )}
              <div className="prod-row">
                {pendingConfirm.token.existingJobCheckpoint ? (
                  <>
                    {!pendingConfirm.token.existingJobCheckpoint.corrupt && (
                      <button
                        type="button"
                        className="prod-btn prod-btn-primary prod-resume-workflow"
                        disabled={busy}
                        onClick={() => void runWrite(pendingConfirm.op, { ...pendingConfirm.payload, resume: true, start_over: false }, true, pendingConfirm)}
                      >
                        Resume
                      </button>
                    )}
                    <button
                      type="button"
                      className="prod-btn prod-start-over-workflow"
                      disabled={busy}
                      onClick={() => void runWrite(pendingConfirm.op, { ...pendingConfirm.payload, resume: false, start_over: true }, true, pendingConfirm)}
                    >
                      Start over
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    className="prod-btn prod-btn-primary prod-confirm-write"
                    disabled={busy}
                    onClick={() => void executeConfirmedWrite(pendingConfirm.op, pendingConfirm.payload, pendingConfirm.token.previewId, pendingConfirm.taskId, true, pendingConfirm.source)}
                  >
                    Confirm &amp; Write Copy
                  </button>
                )}
                <button
                  type="button"
                  className="prod-btn prod-cancel-write"
                  disabled={busy}
                  onClick={() => {
                    setPendingConfirm(null)
                    setStatusMsg({ kind: 'info', text: 'Write cancelled; no file was created.' })
                  }}
                >
                  Cancel
                </button>
              </div>
            </section>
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
                      const nextProf = e.target.value
                      const defs = OPTIMIZE_PROFILE_DEFAULTS[nextProf] ?? OPTIMIZE_PROFILE_DEFAULTS.office
                      setOptProfile(nextProf)
                      setOptJpegQ(defs.jpegQuality)
                      setOptJpegOverridden(false)
                      setOptCleanMeta(defs.cleanMetadata)
                      setOptDedupImages(defs.dedupImages)
                      void window.wpt.productionPrefsSet({ recentProfile: nextProf }).then(setPrefs)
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
                  <label htmlFor="prod-jpeg-q">JPEG Quality ({optJpegQ === null ? 'Lossless' : optJpegQ})</label>
                  <input
                    id="prod-jpeg-q"
                    type="number"
                    min={25}
                    max={98}
                    disabled={optProfile === 'archive'}
                    value={optJpegQ ?? 100}
                    onChange={(e) => {
                      setOptJpegQ(Number(e.target.value))
                      setOptJpegOverridden(true)
                    }}
                  />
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
                    options: {
                      dedupImages: optDedupImages,
                      cleanMetadata: optCleanMeta,
                      ...(optJpegOverridden && optProfile !== 'archive' && optJpegQ !== null ? { jpegQuality: optJpegQ } : {})
                    }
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
                    <option value={6}>6-Up</option>
                    <option value={8}>8-Up</option>
                    <option value={9}>9-Up</option>
                  </select>
                </div>
                <div className="prod-field">
                  <label htmlFor="prod-booklet">Booklet Binding Edge</label>
                  <select id="prod-booklet" value={bookletEdge} onChange={(e) => setBookletEdge(e.target.value)}>
                    <option value="left">Left Edge</option>
                    <option value="right">Right Edge</option>
                  </select>
                </div>
                <div className="prod-field">
                  <label htmlFor="prod-poster-cols">Poster Columns</label>
                  <input id="prod-poster-cols" type="number" min={1} max={5} value={posterCols} onChange={(e) => setPosterCols(Math.max(1, Math.min(5, Number(e.target.value) || 1)))} />
                </div>
                <div className="prod-field">
                  <label htmlFor="prod-poster-rows">Poster Rows</label>
                  <input id="prod-poster-rows" type="number" min={1} max={5} value={posterRows} onChange={(e) => setPosterRows(Math.max(1, Math.min(5, Number(e.target.value) || 1)))} />
                </div>
              </div>
              <div className="prod-row">
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runInspect('production_page_boxes_inspect', {}, setPageBoxes)}>Inspect Page Boxes</button>
                <button type="button" className="prod-btn prod-btn-primary" disabled={busy} onClick={() => void runWrite('production_crop_batch', { mode: cropMode, margins: { left: 18, right: 18, top: 18, bottom: 18 } })}>Crop Copy</button>
                <button type="button" className="prod-btn prod-btn-primary" disabled={busy} onClick={() => void runWrite('production_normalize', { target_size: normSize, scale_mode: 'fit' })}>Normalize Copy</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runWrite('production_deskew', {})}>Deskew Scan</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runWrite('production_impose_nup', { per_sheet: nupCount })}>{nupCount}-Up Layout</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runWrite('production_impose_booklet', { binding_edge: bookletEdge })}>Booklet</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runWrite('production_tile_poster', buildPosterTileArgs(posterCols, posterRows))}>Poster Tile</button>
              </div>
              {pageBoxes && <ResultSummaryCard title="Page Boxes Summary" data={pageBoxes} />}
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
                <div className="prod-field"><label htmlFor="mk-wm-op">Watermark Opacity ({marks.watermarkOpacity})</label><input id="mk-wm-op" type="number" step={0.05} min={0.05} max={1} value={marks.watermarkOpacity} onChange={(e) => updateMarks({ watermarkOpacity: Math.max(0.05, Math.min(1, Number(e.target.value) || 0.16)) })} /></div>
                <div className="prod-field"><label htmlFor="mk-wm-rot">Watermark Rotation (°)</label><input id="mk-wm-rot" type="number" min={-360} max={360} value={marks.watermarkRotation} onChange={(e) => updateMarks({ watermarkRotation: Number(e.target.value) || 0 })} /></div>
                <div className="prod-field"><label htmlFor="mk-bp">Bates Prefix</label><input id="mk-bp" type="text" value={marks.batesPrefix} onChange={(e) => updateMarks({ batesPrefix: e.target.value })} /></div>
                <div className="prod-field"><label htmlFor="mk-bstart">Bates Start</label><input id="mk-bstart" type="number" min={0} value={marks.batesStart} onChange={(e) => updateMarks({ batesStart: Math.max(0, Number(e.target.value) || 0) })} /></div>
                <div className="prod-field"><label htmlFor="mk-bdig">Bates Digits</label><input id="mk-bdig" type="number" min={1} max={12} value={marks.batesDigits} onChange={(e) => updateMarks({ batesDigits: Math.max(1, Math.min(12, Number(e.target.value) || 6)) })} /></div>
                <div className="prod-field"><label htmlFor="mk-pr">Page Range</label><input id="mk-pr" type="text" placeholder="e.g. 1-3, 5" value={marks.pageRange} onChange={(e) => updateMarks({ pageRange: e.target.value })} /></div>
                <div className="prod-field"><label htmlFor="mk-ex">Exclude Pages</label><input id="mk-ex" type="text" placeholder="e.g. 1" value={marks.excludePages} onChange={(e) => updateMarks({ excludePages: e.target.value })} /></div>
                <div className="prod-field"><label htmlFor="mk-sec">Section Title</label><input id="mk-sec" type="text" value={marks.sectionTitle} onChange={(e) => updateMarks({ sectionTitle: e.target.value })} /></div>
              </div>
              <div className="prod-row">
                <label><input type="checkbox" checked={marks.firstPageDifferent} onChange={(e) => updateMarks({ firstPageDifferent: e.target.checked })} /> Different first page</label>
                <label><input type="checkbox" checked={replaceExistingMarks} onChange={(e) => setReplaceExistingMarks(e.target.checked)} /> Replace prior LedgerPDF marks</label>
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
                <button type="button" className="prod-btn prod-btn-primary" disabled={busy} onClick={() => void runWrite('production_marks_apply', marksApplyPayload)}>Apply Marks Copy</button>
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
              {a11yAudit && <ResultSummaryCard title="Accessibility Audit Summary" data={a11yAudit} />}
              {a11yTree && <ResultSummaryCard title="Structure Tree Summary" data={a11yTree} />}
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
                    <option value="print-production">Print Production Preflight</option>
                    <option value="archival-accounting">Archival Accounting Workpaper</option>
                  </select>
                </div>
                <div className="prod-field">
                  <label htmlFor="std-pdfa">PDF/A Target</label>
                  <select id="std-pdfa" value={pdfaLevel} onChange={(e) => setPdfaLevel(e.target.value as '2b')}>
                    <option value="2b">PDF/A-2b</option>
                  </select>
                </div>
              </div>
              <div className="prod-row">
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runInspect('production_standards_inspect', {}, setStdInfo)}>Inspect Standards</button>
                <button type="button" className="prod-btn" disabled={busy} onClick={() => void runInspect('production_preflight_profile', { profile: preflightProfile }, setPreflightRes)}>Run Preflight</button>
                <button type="button" className="prod-btn prod-btn-primary" disabled={busy} onClick={() => void runWrite('production_pdfa_convert', { profile: `pdfa-${pdfaLevel}` })}>Convert to PDF/A-{pdfaLevel}</button>
              </div>
              {stdInfo && <ResultSummaryCard title="Standards Inspection Summary" data={stdInfo} />}
              {preflightRes && <ResultSummaryCard title="Preflight Summary" data={preflightRes} />}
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
                <button type="button" className="prod-btn prod-btn-primary" disabled={busy || batchFiles.length === 0} onClick={() => void runWrite('production_assemble', buildAssembleArgs(batchFiles, includeToc, includeIndex))}>Assemble Selected PDFs</button>
                <button type="button" className="prod-btn" disabled={busy || batchFiles.length === 0} onClick={() => void runWrite('production_portfolio_create', buildPortfolioArgs(batchFiles))}>Create Portfolio</button>
              </div>
              {attachments && <ResultSummaryCard title="Embedded Attachments Summary" data={attachments} />}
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
              {cleanupClassify && <ResultSummaryCard title="Page Classification Summary" data={cleanupClassify} />}
              {cleanupBlanks && <ResultSummaryCard title="Blank-Page Detection Summary" data={cleanupBlanks} />}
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
                <div className="prod-field">
                  <label htmlFor="prod-wf-engagement">Engagement name (for header workflows)</label>
                  <input
                    id="prod-wf-engagement"
                    type="text"
                    value={wfEngagementName}
                    onChange={(e) => setWfEngagementName(e.target.value)}
                  />
                </div>
              </div>
              <div className="prod-row">
                <label><input type="checkbox" checked={wfDryRun} onChange={(e) => setWfDryRun(e.target.checked)} /> Dry-run preview only (write no files)</label>
                <button
                  type="button"
                  className="prod-btn prod-btn-primary"
                  disabled={busy || (batchFiles.length === 0 && !source)}
                  onClick={() => void runWrite('production_workflow_run', { ...buildWorkflowRunArgs(selectedWorkflowId, batchFiles, source, wfDryRun), section_title: wfEngagementName }, true)}
                >
                  {wfDryRun ? 'Run Dry-Run Plan' : 'Execute Workflow'}
                </button>
                {timedOutWorkflow && (
                  <button
                    type="button"
                    className="prod-btn prod-resume-timeout-workflow"
                    disabled={busy}
                    onClick={() => void runWrite('production_workflow_run', { ...timedOutWorkflow.payload, resume: true, start_over: false }, true, timedOutWorkflow)}
                  >
                    Resume Timed-Out Workflow{timedOutWorkflow.files ? ` for ${timedOutWorkflow.files}` : ''}
                  </button>
                )}
              </div>

              <h3 style={{ marginTop: 14 }}>Agent Handoff Queue ({handoffs.length})</h3>
              {queueError && (
                <div role="alert" className="prod-banner prod-banner-error" data-queue-error="true">
                  Queue error (file preserved unchanged): {queueError}
                </div>
              )}
              {handoffs.length === 0 && !queueError ? (
                <div className="prod-ws-sub">No agent-proposed production operations waiting for approval.</div>
              ) : handoffs.length > 0 && (
                <table className="prod-table" aria-label="Agent handoff proposals">
                  <thead><tr><th>ID</th><th>Operation</th><th>Files & Options</th><th>Reason, Losses & Warnings</th><th>Status</th><th>Action</th></tr></thead>
                  <tbody>
                    {handoffs.map((h) => {
                      const needsDestructiveConfirm = Boolean(h.requiredConfirmations?.includes('confirm_destructive'))
                      const destructiveChecked = Boolean(handoffConfirmations[h.id])
                      const displayStatus = h.expired
                        ? 'expired'
                        : h.status === 'interrupted'
                          ? 'interrupted, check output'
                          : h.status === 'executed'
                            ? 'done'
                            : h.status === 'partly_done'
                              ? 'partly done'
                              : h.status
                      return (
                      <tr key={h.id} data-handoff-id={h.id} data-handoff-status={h.status}>
                        <td className="prod-mono">{h.id}</td>
                        <td>{h.operation}</td>
                        <td className="prod-mono">
                          <div>In: {Object.entries(h.inputHashes ?? {}).map(([p, sha]) => `${p.split(/[/\\]/).pop()} (${sha.slice(0, 8)})`).join(', ') || h.sourcePath.split(/[/\\]/).pop()}</div>
                          <div>Out: {(h.destination || h.outputPath).split(/[/\\]/).pop()}</div>
                          {h.checkpointPath && <div>Checkpoint: {h.checkpointPath.split(/[/\\]/).pop()}</div>}
                          <div>Opts: {JSON.stringify(h.params)}</div>
                        </td>
                        <td>
                          <div>{h.reason}</div>
                          {h.willChange?.length > 0 && (
                            <div className="prod-ws-sub">Changes: {h.willChange.join(' | ')}</div>
                          )}
                          <div className="prod-ws-sub">
                            Fresh Losses: {h.potentialLosses?.length > 0 ? h.potentialLosses.join('; ') : 'None detected'}
                          </div>
                          {(h.warnings?.length ?? 0) > 0 && (
                            <div className="prod-ws-sub" data-handoff-warnings="true" style={{ color: '#b7791f' }}>
                              Warnings: {h.warnings!.join('; ')}
                            </div>
                          )}
                          {(h.stepErrors?.length ?? 0) > 0 && (
                            <div className="prod-ws-sub" data-handoff-step-errors="true" style={{ color: '#c0392b' }}>
                              Step errors: {h.stepErrors!.join('; ')}
                            </div>
                          )}
                          {needsDestructiveConfirm && h.status === 'pending' && (
                            <label className="prod-ws-sub" style={{ display: 'block', marginTop: 4 }}>
                              <input
                                type="checkbox"
                                checked={destructiveChecked}
                                onChange={(e) => setHandoffConfirmations((prev) => ({ ...prev, [h.id]: e.target.checked }))}
                              /> Confirm destructive operation (required)
                            </label>
                          )}
                          {h.resolutionNote && h.status !== 'pending' && (
                            <div className="prod-ws-sub">Note: {h.resolutionNote}</div>
                          )}
                          {h.previewError && (
                            <div className="prod-ws-sub" style={{ color: '#c0392b' }}>Blocked: {h.previewError}</div>
                          )}
                        </td>
                        <td>{displayStatus}</td>
                        <td>
                          {h.status === 'pending' && (
                            <>
                              <button
                                type="button"
                                className="prod-btn prod-btn-primary prod-handoff-approve"
                                disabled={busy || Boolean(h.expired) || Boolean(h.previewError) || !h.approvalDigest || (needsDestructiveConfirm && !destructiveChecked)}
                                onClick={() => void resolveHandoff(h.id, 'approved', h.approvalDigest, needsDestructiveConfirm ? { confirm_destructive: destructiveChecked } : undefined)}
                              >
                                Approve &amp; Run
                              </button>{' '}
                              <button type="button" className="prod-btn prod-btn-danger prod-handoff-reject" disabled={busy} onClick={() => void resolveHandoff(h.id, 'rejected')}>Reject</button>
                            </>
                          )}
                          {h.status === 'interrupted' && (
                            <button
                              type="button"
                              className="prod-btn prod-handoff-dismiss"
                              disabled={busy}
                              onClick={() => void resolveHandoff(h.id, 'dismiss')}
                            >
                              Dismiss
                            </button>
                          )}
                        </td>
                      </tr>
                    )})}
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
