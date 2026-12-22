import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { escapeCompareBidi, type CompareSelection } from '../../../shared/compare-pages'
import type {
  RevisionAlignment,
  RevisionDecisionEntry,
  RevisionDiffPairDesktopResult,
  RevisionOverrides,
  RevisionReportExportResult,
  RevisionReportPreview,
  RevisionRollforwardApplyResult,
  RevisionRollforwardPreview
} from '../../../shared/revision-rollforward'

type FilterKind = 'all' | 'changed' | 'needs_review' | 'unresolved' | 'added' | 'removed' | 'groups'
type PanelTab = 'mappings' | 'rollforward' | 'reports' | 'history'

interface RowItem {
  key: string
  category: 'mapping' | 'unresolved' | 'added' | 'removed' | 'group'
  statusLabel: string
  badge: string
  beforePage?: number
  afterPage?: number
  beforeLabel?: string
  afterLabel?: string
  score?: number
  needsReview?: boolean
  explanation: string
  searchText: string
  raw: Record<string, unknown>
}

interface HistorySnapshot {
  overrides: RevisionOverrides
  decisions: RevisionDecisionEntry[]
}

const VIRTUAL_WINDOW = 60

function imageUrl(base64: string): string {
  return `data:image/png;base64,${base64}`
}

function makeDecision(action: string, reason: string, detail?: Record<string, unknown>): RevisionDecisionEntry {
  return {
    id: `dec_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
    action,
    actorKind: 'human',
    actorLabel: 'Reviewer',
    reason,
    at: new Date().toISOString(),
    detail
  }
}

export function CompareRevisionWorkspace({
  before,
  after
}: {
  before: CompareSelection
  after: CompareSelection
}): React.JSX.Element {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [staleWarning, setStaleWarning] = useState('')
  const [alignment, setAlignment] = useState<RevisionAlignment | null>(null)
  const [overrides, setOverrides] = useState<RevisionOverrides>({})
  const [decisions, setDecisions] = useState<RevisionDecisionEntry[]>([])
  const [undoStack, setUndoStack] = useState<HistorySnapshot[]>([])
  const [redoStack, setRedoStack] = useState<HistorySnapshot[]>([])

  const [tab, setTab] = useState<PanelTab>('mappings')
  const [filter, setFilter] = useState<FilterKind>('all')
  const [search, setSearch] = useState('')
  const [windowStart, setWindowStart] = useState(0)
  const [selectedKey, setSelectedKey] = useState<string | null>(null)

  const [diffBusy, setDiffBusy] = useState(false)
  const [diffResult, setDiffResult] = useState<RevisionDiffPairDesktopResult | null>(null)
  const [showRawView, setShowRawView] = useState(false)
  const [showAfterOnly, setShowAfterOnly] = useState(false)
  const [syncScroll, setSyncScroll] = useState(true)
  const [beforeZoom, setBeforeZoom] = useState(100)
  const [afterZoom, setAfterZoom] = useState(100)

  const [pinTargetBefore, setPinTargetBefore] = useState('')
  const [pinTargetAfter, setPinTargetAfter] = useState('')
  const [ignoreReason, setIgnoreReason] = useState('')
  const [commentText, setCommentText] = useState('')

  const [rollPreview, setRollPreview] = useState<RevisionRollforwardPreview | null>(null)
  const [rollSelected, setRollSelected] = useState<Set<string>>(new Set())
  const [rollApplyResult, setRollApplyResult] = useState<RevisionRollforwardApplyResult | null>(null)

  const [reportPreview, setReportPreview] = useState<RevisionReportPreview | null>(null)
  const [reportExportResult, setReportExportResult] = useState<RevisionReportExportResult | null>(null)
  const [financialFindingsByPair, setFinancialFindingsByPair] = useState<Record<string, unknown[]>>({})
  const [flaggedYearChecksByPair, setFlaggedYearChecksByPair] = useState<Record<string, unknown[]>>({})
  const [comparedPairs, setComparedPairs] = useState<string[]>([])
  const [incompletePairs, setIncompletePairs] = useState<string[]>([])

  const financialFindings = useMemo(
    () => Object.values(financialFindingsByPair).flat(),
    [financialFindingsByPair]
  )
  const flaggedYearChecks = useMemo(
    () => Object.values(flaggedYearChecksByPair).flat(),
    [flaggedYearChecksByPair]
  )

  // RF-13: clear stale rollforward & report previews whenever alignment, decisions, or session changes.
  const clearDerivedState = useCallback(() => {
    setRollPreview(null)
    setRollSelected(new Set())
    setRollApplyResult(null)
    setReportPreview(null)
    setReportExportResult(null)
  }, [])

  const beforePaneRef = useRef<HTMLDivElement>(null)
  const afterPaneRef = useRef<HTMLDivElement>(null)
  const syncingRef = useRef(false)
  const genRef = useRef(0)

  const runAlign = useCallback(async (nextOverrides?: RevisionOverrides) => {
    const run = ++genRef.current
    setBusy(true)
    setError('')
    setNotice('')
    clearDerivedState()
    try {
      const ov = nextOverrides ?? overrides
      const res = await window.wpt.revisionIndexAlign({
        beforeId: before.sourceId,
        afterId: after.sourceId,
        overrides: ov,
        fastMode: false,
        renderVisual: true
      })
      if (run !== genRef.current) return
      // RF-17: prune findings, flagged year checks, comparedPairs, and incompletePairs for pairs no longer matched!
      const validPairs = new Set(res.alignment.mappings.map((m) => `${m.beforePage}:${m.afterPage}`))
      setFinancialFindingsByPair((prev) =>
        Object.fromEntries(Object.entries(prev).filter(([k]) => validPairs.has(k)))
      )
      setFlaggedYearChecksByPair((prev) =>
        Object.fromEntries(Object.entries(prev).filter(([k]) => validPairs.has(k)))
      )
      setComparedPairs((prev) => prev.filter((k) => validPairs.has(k)))
      setIncompletePairs((prev) => prev.filter((k) => validPairs.has(k)))
      setAlignment(res.alignment)
      setWindowStart(0)
      setNotice(`Aligned ${res.alignment.summary.matchedCount} matched page(s), ${res.alignment.summary.unresolvedCount} unresolved, ${res.alignment.summary.groupCount} group(s) in ${res.alignment.alignElapsedMs} ms.`)
    } catch (err) {
      if (run === genRef.current) {
        setError(err instanceof Error ? err.message : 'Alignment failed.')
      }
    } finally {
      if (run === genRef.current) setBusy(false)
    }
  }, [before.sourceId, after.sourceId, overrides, clearDerivedState])

  const cancelAlign = async () => {
    ++genRef.current
    setBusy(false)
    try { await window.wpt.revisionCancel() } catch { /* ignore */ }
    setNotice('Alignment cancelled.')
  }

  const pushHistory = (prevOverrides: RevisionOverrides, prevDecisions: RevisionDecisionEntry[]) => {
    setUndoStack((s) => [...s.slice(-29), { overrides: prevOverrides, decisions: prevDecisions }])
    setRedoStack([])
  }

  const applyOverrideAndDecision = async (nextOverrides: RevisionOverrides, entry: RevisionDecisionEntry) => {
    pushHistory(overrides, decisions)
    const nextDecisions = [...decisions, entry]
    setOverrides(nextOverrides)
    setDecisions(nextDecisions)
    setNotice(`Recorded ${entry.action} (human). Recomputing alignment…`)
    await runAlign(nextOverrides)
  }

  const undo = async () => {
    if (!undoStack.length) return
    const prev = undoStack[undoStack.length - 1]
    setUndoStack((s) => s.slice(0, -1))
    setRedoStack((s) => [...s, { overrides, decisions }])
    setOverrides(prev.overrides)
    setDecisions(prev.decisions)
    setNotice('Undid last reviewer decision.')
    await runAlign(prev.overrides)
  }

  const redo = async () => {
    if (!redoStack.length) return
    const next = redoStack[redoStack.length - 1]
    setRedoStack((s) => s.slice(0, -1))
    setUndoStack((s) => [...s, { overrides, decisions }])
    setOverrides(next.overrides)
    setDecisions(next.decisions)
    setNotice('Redid reviewer decision.')
    await runAlign(next.overrides)
  }

  const rows = useMemo<RowItem[]>(() => {
    if (!alignment) return []
    const items: RowItem[] = []
    for (const m of alignment.mappings) {
      const lbl = `b:${m.beforePage + 1} (${m.beforeLabel ?? ''}) -> a:${m.afterPage + 1} (${m.afterLabel ?? ''}) ${m.kind} ${m.status} ${m.explanation ?? ''}`
      items.push({
        key: `map:${m.beforePage}:${m.afterPage}`,
        category: 'mapping',
        statusLabel: m.needsReview ? 'REVIEW' : m.status === 'unchanged' ? 'EXACT' : 'MATCHED',
        badge: m.kind,
        beforePage: m.beforePage,
        afterPage: m.afterPage,
        beforeLabel: m.beforeLabel,
        afterLabel: m.afterLabel,
        score: m.score,
        needsReview: m.needsReview,
        explanation: m.explanation ?? '',
        searchText: lbl.toLowerCase(),
        raw: m as Record<string, unknown>
      })
    }
    for (const g of alignment.groups) {
      const desc = `group ${g.kind} before:${g.beforePages.map((p) => p + 1).join(',')} after:${g.afterPages.map((p) => p + 1).join(',')}`
      items.push({
        key: `grp:${g.kind}:${g.beforePages.join(',')}:${g.afterPages.join(',')}`,
        category: 'group',
        statusLabel: 'GROUP',
        badge: g.kind,
        explanation: g.explanation ?? desc,
        needsReview: true,
        searchText: desc.toLowerCase(),
        raw: g as Record<string, unknown>
      })
    }
    for (const u of alignment.unresolved) {
      const pg = u.side === 'before' ? u.beforePage : u.afterPage
      items.push({
        key: `unr:${u.side}:${pg ?? -1}:${u.reason}`,
        category: 'unresolved',
        statusLabel: 'UNRESOLVED',
        badge: u.side,
        beforePage: u.beforePage,
        afterPage: u.afterPage,
        beforeLabel: u.beforeLabel,
        afterLabel: u.afterLabel,
        needsReview: true,
        explanation: u.explanation ?? u.reason,
        searchText: `unresolved ${u.side} ${(pg ?? 0) + 1} ${u.reason} ${u.explanation ?? ''}`.toLowerCase(),
        raw: u as Record<string, unknown>
      })
    }
    for (const a of alignment.added) {
      items.push({
        key: `add:${a.afterPage ?? -1}`,
        category: 'added',
        statusLabel: 'ADDED',
        badge: a.kind,
        afterPage: a.afterPage,
        afterLabel: a.afterLabel,
        explanation: `Page added in revised PDF (position ${(a.afterPage ?? 0) + 1}).`,
        searchText: `added ${(a.afterPage ?? 0) + 1} ${a.afterLabel ?? ''}`.toLowerCase(),
        raw: a as Record<string, unknown>
      })
    }
    for (const r of alignment.removed) {
      items.push({
        key: `rem:${r.beforePage ?? -1}`,
        category: 'removed',
        statusLabel: 'REMOVED',
        badge: r.kind,
        beforePage: r.beforePage,
        beforeLabel: r.beforeLabel,
        explanation: `Page removed from revised PDF (position ${(r.beforePage ?? 0) + 1}).`,
        searchText: `removed ${(r.beforePage ?? 0) + 1} ${r.beforeLabel ?? ''}`.toLowerCase(),
        raw: r as Record<string, unknown>
      })
    }
    return items
  }, [alignment])

  const filteredRows = useMemo(() => {
    const q = search.trim().toLowerCase()
    return rows.filter((row) => {
      if (filter === 'changed' && row.statusLabel === 'EXACT') return false
      if (filter === 'needs_review' && !row.needsReview) return false
      if (filter === 'unresolved' && row.category !== 'unresolved') return false
      if (filter === 'added' && row.category !== 'added') return false
      if (filter === 'removed' && row.category !== 'removed') return false
      if (filter === 'groups' && row.category !== 'group') return false
      if (q && !row.searchText.includes(q)) return false
      return true
    })
  }, [rows, filter, search])

  const visibleRows = filteredRows.slice(windowStart, windowStart + VIRTUAL_WINDOW)
  const selectedRow = filteredRows.find((r) => r.key === selectedKey) ?? null

  const openEvidence = useCallback(async (row: RowItem) => {
    setSelectedKey(row.key)
    setDiffResult(null)
    if (row.beforePage === undefined || row.afterPage === undefined) return
    setDiffBusy(true)
    setError('')
    try {
      const res = await window.wpt.revisionDiffPair({
        beforeId: before.sourceId,
        afterId: after.sourceId,
        beforePage: row.beforePage,
        afterPage: row.afterPage,
        suppressScanNoise: !showRawView,
        suppressBackground: !showRawView,
        includeImages: true
      })
      setDiffResult(res)
      const pairKey = `${row.beforePage}:${row.afterPage}`
      // RF-13: replace per-pair findings and flagged year checks so viewing a page pair twice never duplicates them.
      setFinancialFindingsByPair((prev) => ({ ...prev, [pairKey]: res.financial.findings }))
      setFlaggedYearChecksByPair((prev) => ({ ...prev, [pairKey]: res.financial.flaggedYearChecks ?? [] }))
      setComparedPairs((prev) => (prev.includes(pairKey) ? prev : [...prev, pairKey]))
      if (res.diff.textTruncated || res.financial.incomplete) {
        setIncompletePairs((prev) => (prev.includes(pairKey) ? prev : [...prev, pairKey]))
      } else {
        setIncompletePairs((prev) => prev.filter((k) => k !== pairKey))
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not inspect page evidence.')
    } finally {
      setDiffBusy(false)
    }
  }, [before.sourceId, after.sourceId, showRawView])

  // Keyboard navigation: Alt+ArrowDown / Alt+ArrowUp or j/k when not typing in an input
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      const tag = (ev.target as HTMLElement | null)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
      if (!filteredRows.length) return
      const idx = filteredRows.findIndex((r) => r.key === selectedKey)
      if ((ev.altKey && ev.key === 'ArrowDown') || (!ev.metaKey && !ev.ctrlKey && ev.key === 'j')) {
        ev.preventDefault()
        const next = filteredRows[Math.min(filteredRows.length - 1, idx + 1)]
        if (next) void openEvidence(next)
      } else if ((ev.altKey && ev.key === 'ArrowUp') || (!ev.metaKey && !ev.ctrlKey && ev.key === 'k')) {
        ev.preventDefault()
        const prev = filteredRows[Math.max(0, idx <= 0 ? 0 : idx - 1)]
        if (prev) void openEvidence(prev)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [filteredRows, selectedKey, openEvidence])

  const handleSyncScroll = (source: 'before' | 'after') => {
    if (!syncScroll || syncingRef.current) return
    const srcEl = source === 'before' ? beforePaneRef.current : afterPaneRef.current
    const dstEl = source === 'before' ? afterPaneRef.current : beforePaneRef.current
    if (!srcEl || !dstEl) return
    syncingRef.current = true
    const ratio = srcEl.scrollHeight > srcEl.clientHeight ? srcEl.scrollTop / (srcEl.scrollHeight - srcEl.clientHeight) : 0
    dstEl.scrollTop = ratio * Math.max(0, dstEl.scrollHeight - dstEl.clientHeight)
    requestAnimationFrame(() => { syncingRef.current = false })
  }

  const saveSession = async () => {
    if (!alignment) return
    try {
      const saved = await window.wpt.revisionSessionSave({
        session: {
          schemaVersion: 1,
          beforeSha256: alignment.beforeSha256,
          afterSha256: alignment.afterSha256,
          beforeName: before.name,
          afterName: after.name,
          overrides,
          decisions,
          alignment
        }
      })
      if (saved) setNotice(`Saved comparison session (${saved.bytes} bytes).`)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save comparison session.')
    }
  }

  const loadSession = async () => {
    try {
      const loaded = await window.wpt.revisionSessionLoad({
        beforeId: before.sourceId,
        afterId: after.sourceId
      })
      if (!loaded) return
      const sess = (loaded.session ?? loaded) as Record<string, unknown>
      if (loaded.stale || loaded.beforeChanged || loaded.afterChanged) {
        setStaleWarning('One or both selected PDFs changed since this session was saved. Re-run alignment before trusting carried decisions.')
      } else {
        setStaleWarning('')
      }
      clearDerivedState()
      setFinancialFindingsByPair({})
      setFlaggedYearChecksByPair({})
      setComparedPairs([])
      setIncompletePairs([])
      if (sess.alignment) setAlignment(sess.alignment as RevisionAlignment)
      if (sess.overrides) setOverrides(sess.overrides as RevisionOverrides)
      if (Array.isArray(sess.decisions)) setDecisions(sess.decisions as RevisionDecisionEntry[])
      setNotice('Comparison session reopened.')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not reopen comparison session.')
    }
  }

  const runRollforwardPreview = async () => {
    if (!alignment) return
    setError('')
    try {
      const prev = await window.wpt.revisionRollforwardPreview({
        beforeId: before.sourceId,
        afterId: after.sourceId,
        alignment: alignment as unknown as Record<string, unknown>
      })
      if (!prev) return
      setRollPreview(prev)
      setRollApplyResult(null)
      setRollSelected(new Set(prev.items.filter((i) => i.classification === 'transferable').map((i) => i.itemId)))
      setTab('rollforward')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not preview rollforward.')
    }
  }

  const runRollforwardApply = async () => {
    if (!rollPreview) return
    setError('')
    try {
      const applied = await window.wpt.revisionRollforwardApply({
        beforeId: before.sourceId,
        afterId: after.sourceId,
        selectedItemIds: [...rollSelected],
        expectedPreviewId: rollPreview.previewId
      })
      if (applied) {
        setRollApplyResult(applied)
        setNotice(`Rollforward binder saved and reopen-verified (${applied.transferredCount} items, ${applied.preservedOpenExceptions} open exception(s) preserved).`)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Rollforward failed.')
    }
  }

  const runReportPreview = async () => {
    if (!alignment) return
    setError('')
    try {
      const prev = await window.wpt.revisionReportPreview({
        alignment: alignment as unknown as Record<string, unknown>,
        financialFindings,
        flaggedYearChecks,
        rollforwardPreviewId: rollPreview?.previewId,
        decisions,
        incompletePairs,
        comparedPairs
      })
      setReportPreview(prev)
      setTab('reports')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Report preview failed.')
    }
  }

  const runReportExport = async () => {
    if (!alignment) return
    setError('')
    try {
      const exported = await window.wpt.revisionReportExport({
        alignment: alignment as unknown as Record<string, unknown>,
        stem: 'revision-report',
        financialFindings,
        flaggedYearChecks,
        rollforwardPreviewId: rollPreview?.previewId,
        decisions,
        incompletePairs,
        comparedPairs
      })
      if (exported) {
        setReportExportResult(exported)
        setNotice('Exported reconciled accessible PDF, Excel (.xlsx), and JSON reports.')
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Report export failed.')
    }
  }

  return (
    <div className="compare-revision-root" aria-label="Document revision comparison workspace">
      <div className="compare-revision-bar">
        <div className="compare-revision-meta">
          <strong><bdi dir="auto">{escapeCompareBidi(before.name)}</bdi></strong> ({before.pageCount} pp)
          {' → '}
          <strong><bdi dir="auto">{escapeCompareBidi(after.name)}</bdi></strong> ({after.pageCount} pp)
        </div>
        <div className="compare-revision-actions">
          <button type="button" className="primary" disabled={busy} onClick={() => void runAlign()}>
            {busy ? 'Aligning…' : alignment ? 'Re-run alignment' : 'Align documents'}
          </button>
          {busy && <button type="button" onClick={() => void cancelAlign()}>Cancel</button>}
          <button type="button" disabled={!undoStack.length || busy} onClick={() => void undo()}>Undo</button>
          <button type="button" disabled={!redoStack.length || busy} onClick={() => void redo()}>Redo</button>
          <button type="button" disabled={!alignment} onClick={() => void saveSession()}>Save session…</button>
          <button type="button" onClick={() => void loadSession()}>Open session…</button>
        </div>
      </div>

      {staleWarning && <p className="compare-error" role="alert">{staleWarning}</p>}
      {error && <p className="compare-error" role="alert">{error}</p>}
      {notice && <p className="compare-limits" role="status">{notice}</p>}

      {alignment && (
        <div className="compare-revision-summary" role="status">
          <span><strong>{alignment.summary.matchedCount}</strong> matched</span>
          <span><strong>{alignment.summary.unresolvedCount}</strong> unresolved</span>
          <span><strong>{alignment.summary.groupCount}</strong> split/merge</span>
          <span><strong>{alignment.summary.addedCount}</strong> added</span>
          <span><strong>{alignment.summary.removedCount}</strong> removed</span>
          <span><strong>{alignment.summary.needsReviewCount}</strong> need review</span>
          <span>candidates: {alignment.candidateCount}</span>
        </div>
      )}

      <div className="compare-revision-tabs" role="tablist" aria-label="Revision workspace sections">
        <button type="button" role="tab" aria-selected={tab === 'mappings'} onClick={() => setTab('mappings')}>
          Mappings &amp; evidence ({filteredRows.length})
        </button>
        <button type="button" role="tab" aria-selected={tab === 'rollforward'} onClick={() => { setTab('rollforward'); if (!rollPreview && alignment) void runRollforwardPreview() }}>
          Rollforward
        </button>
        <button type="button" role="tab" aria-selected={tab === 'reports'} onClick={() => { setTab('reports'); if (!reportPreview && alignment) void runReportPreview() }}>
          Reports
        </button>
        <button type="button" role="tab" aria-selected={tab === 'history'} onClick={() => setTab('history')}>
          History ({decisions.length})
        </button>
      </div>

      {tab === 'mappings' && alignment && (
        <div className="compare-revision-body">
          <div className="compare-revision-controls">
            <input type="search" aria-label="Filter mappings" placeholder="Search page, label, status…" value={search}
              onChange={(e) => { setSearch(e.target.value); setWindowStart(0) }} />
            <select aria-label="Filter category" value={filter} onChange={(e) => { setFilter(e.target.value as FilterKind); setWindowStart(0) }}>
              <option value="all">All ({rows.length})</option>
              <option value="changed">Changed / Review</option>
              <option value="needs_review">Needs review</option>
              <option value="unresolved">Unresolved queue ({alignment.summary.unresolvedCount})</option>
              <option value="groups">Split / merge groups ({alignment.summary.groupCount})</option>
              <option value="added">Added ({alignment.summary.addedCount})</option>
              <option value="removed">Removed ({alignment.summary.removedCount})</option>
            </select>
            <div className="compare-revision-pager">
              <button type="button" disabled={windowStart === 0} onClick={() => setWindowStart((s) => Math.max(0, s - VIRTUAL_WINDOW))}>Prev</button>
              <span>{filteredRows.length ? `${windowStart + 1}–${Math.min(filteredRows.length, windowStart + VIRTUAL_WINDOW)} of ${filteredRows.length}` : '0'}</span>
              <button type="button" disabled={windowStart + VIRTUAL_WINDOW >= filteredRows.length} onClick={() => setWindowStart((s) => s + VIRTUAL_WINDOW)}>Next</button>
            </div>
          </div>

          <div className="compare-revision-split">
            <ul className="compare-revision-list" aria-label="Aligned pages and unresolved items">
              {visibleRows.map((row) => (
                <li key={row.key}>
                  <button type="button" className={selectedKey === row.key ? 'active' : ''} onClick={() => void openEvidence(row)}>
                    <span className="rev-badge">[{row.statusLabel}]</span>
                    <span className="rev-pages">
                      {row.beforePage !== undefined ? `B p.${row.beforePage + 1}${row.beforeLabel ? ` (${escapeCompareBidi(row.beforeLabel)})` : ''}` : '—'}
                      {' → '}
                      {row.afterPage !== undefined ? `A p.${row.afterPage + 1}${row.afterLabel ? ` (${escapeCompareBidi(row.afterLabel)})` : ''}` : '—'}
                    </span>
                    <span className="rev-meta">{row.badge}{row.score !== undefined ? ` · ${row.score.toFixed(2)}` : ''}</span>
                  </button>
                </li>
              ))}
              {!visibleRows.length && <li className="compare-limits">No items match this filter.</li>}
            </ul>

            <section className="compare-revision-detail" aria-label="Selected pair evidence and reviewer controls">
              {!selectedRow && <p className="compare-limits">Select a row (or press j / k) to inspect visual, text, and financial evidence.</p>}
              {selectedRow && (
                <>
                  <h3>{selectedRow.statusLabel} · {selectedRow.badge}</h3>
                  <p className="compare-limits">{selectedRow.explanation}</p>

                  <div className="compare-revision-review-actions">
                    {selectedRow.beforePage !== undefined && selectedRow.afterPage !== undefined && (
                      <>
                        <button type="button" onClick={() => void applyOverrideAndDecision(
                          { ...overrides, pins: [...(overrides.pins ?? []), [selectedRow.beforePage!, selectedRow.afterPage!]] },
                          makeDecision('pin_mapping', 'Reviewer pinned mapping', { beforePage: selectedRow.beforePage, afterPage: selectedRow.afterPage })
                        )}>Pin</button>
                        <button type="button" onClick={() => void applyOverrideAndDecision(
                          { ...overrides, unpairedBefore: [...(overrides.unpairedBefore ?? []), selectedRow.beforePage!], unpairedAfter: [...(overrides.unpairedAfter ?? []), selectedRow.afterPage!] },
                          makeDecision('unpair_mapping', 'Reviewer unpaired mapping', { beforePage: selectedRow.beforePage, afterPage: selectedRow.afterPage })
                        )}>Unpair</button>
                        <button type="button" onClick={() => void applyOverrideAndDecision(
                          overrides,
                          makeDecision('accept_mapping', 'Reviewer accepted proposed mapping', { beforePage: selectedRow.beforePage, afterPage: selectedRow.afterPage })
                        )}>Accept</button>
                        <button type="button" onClick={() => void applyOverrideAndDecision(
                          overrides,
                          makeDecision('defer_mapping', 'Deferred for follow-up review', { beforePage: selectedRow.beforePage, afterPage: selectedRow.afterPage })
                        )}>Defer</button>
                      </>
                    )}
                    <input type="text" aria-label="Ignore reason" placeholder="Reason to ignore…" value={ignoreReason} onChange={(e) => setIgnoreReason(e.target.value)} />
                    <button type="button" disabled={!ignoreReason.trim()} onClick={() => {
                      void applyOverrideAndDecision(overrides, makeDecision('ignore_item', ignoreReason.trim(), { key: selectedRow.key }))
                      setIgnoreReason('')
                    }}>Ignore</button>
                    <input type="text" aria-label="Reviewer comment" placeholder="Add review comment…" value={commentText} onChange={(e) => setCommentText(e.target.value)} />
                    <button type="button" disabled={!commentText.trim()} onClick={() => {
                      setDecisions((d) => [...d, makeDecision('comment', commentText.trim(), { key: selectedRow.key })])
                      setCommentText('')
                    }}>Comment</button>
                  </div>

                  <div className="compare-revision-rematch">
                    <label>Rematch B p.<input type="number" min={1} max={before.pageCount} value={pinTargetBefore} onChange={(e) => setPinTargetBefore(e.target.value)} /></label>
                    <label>to A p.<input type="number" min={1} max={after.pageCount} value={pinTargetAfter} onChange={(e) => setPinTargetAfter(e.target.value)} /></label>
                    <button type="button" disabled={!pinTargetBefore || !pinTargetAfter} onClick={() => {
                      const b = Number(pinTargetBefore) - 1
                      const a = Number(pinTargetAfter) - 1
                      if (b >= 0 && b < before.pageCount && a >= 0 && a < after.pageCount) {
                        void applyOverrideAndDecision(
                          { ...overrides, pins: [...(overrides.pins ?? []), [b, a]] },
                          makeDecision('rematch_pin', 'Manual rematch pin', { beforePage: b, afterPage: a })
                        )
                      }
                    }}>Pin rematch</button>
                  </div>

                  {diffBusy && <p role="status">Computing semantic, visual, and financial evidence…</p>}
                  {diffResult && (
                    <div className="compare-revision-evidence">
                      <div className="compare-revision-view-controls">
                        <label><input type="checkbox" checked={syncScroll} onChange={(e) => setSyncScroll(e.target.checked)} /> Linked scroll</label>
                        <label><input type="checkbox" checked={showRawView} onChange={(e) => setShowRawView(e.target.checked)} /> Raw view (no filters)</label>
                        <label><input type="checkbox" checked={showAfterOnly} onChange={(e) => setShowAfterOnly(e.target.checked)} /> After-only toggle</label>
                        <label>B zoom <input type="range" min={50} max={200} value={beforeZoom} onChange={(e) => setBeforeZoom(Number(e.target.value))} /> {beforeZoom}%</label>
                        <label>A zoom <input type="range" min={50} max={200} value={afterZoom} onChange={(e) => setAfterZoom(Number(e.target.value))} /> {afterZoom}%</label>
                      </div>
                      <p className="compare-limits">
                        Verdict: <strong>{diffResult.diff.verdict.toUpperCase()}</strong>
                        {' · '}Filters: {diffResult.diff.appliedFilters.join(', ') || 'none'}
                        {(diffResult.diff.embeddedActionsDetected.before.length > 0 || diffResult.diff.embeddedActionsDetected.after.length > 0)
                          ? ` · Embedded actions flagged (not executed): before=[${diffResult.diff.embeddedActionsDetected.before.join(', ')}], after=[${diffResult.diff.embeddedActionsDetected.after.join(', ')}]`
                          : ''}
                      </p>
                      {(diffResult.diff.textTruncated || diffResult.financial.incomplete) && (
                        <p className="compare-error" role="alert">
                          Text extraction reached its limit on this page pair; the financial comparison is INCOMPLETE.
                        </p>
                      )}
                      {(diffResult.beforeImage || diffResult.afterImage) && (
                        <div className="compare-revision-panes">
                          {!showAfterOnly && diffResult.beforeImage && (
                            <div ref={beforePaneRef} className="rev-pane" onScroll={() => handleSyncScroll('before')}>
                              <img src={imageUrl(diffResult.beforeImage)} alt="Before page" style={{ width: `${beforeZoom}%` }} />
                            </div>
                          )}
                          {diffResult.afterImage && (
                            <div ref={afterPaneRef} className="rev-pane" onScroll={() => handleSyncScroll('after')}>
                              <img src={imageUrl(diffResult.afterImage)} alt="After page" style={{ width: `${afterZoom}%` }} />
                            </div>
                          )}
                        </div>
                      )}
                      {(diffResult.financial.flaggedYearChecks?.length ?? 0) > 0 && (
                        <div className="compare-revision-flagged" role="region" aria-label="Possible year checks">
                          <h4 className="compare-error">
                            Flagged to check — may be a year ({diffResult.financial.flaggedYearCount ?? diffResult.financial.flaggedYearChecks.length})
                          </h4>
                          <table className="compare-revision-table" aria-label="Possible year or ambiguous bare number changes">
                            <thead>
                              <tr><th>Row</th><th>Before</th><th>After</th><th>Note</th></tr>
                            </thead>
                            <tbody>
                              {diffResult.financial.flaggedYearChecks.map((fy, i) => (
                                <tr key={i}>
                                  <td><bdi dir="auto">{escapeCompareBidi(String(fy.label ?? ''))}</bdi></td>
                                  <td>{escapeCompareBidi(String((fy.beforeValue as Record<string, unknown> | null)?.rawText ?? '—'))}</td>
                                  <td>{escapeCompareBidi(String((fy.afterValue as Record<string, unknown> | null)?.rawText ?? '—'))}</td>
                                  <td>{escapeCompareBidi(String(fy.message ?? 'may be a year, check'))}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                      {diffResult.financial.findings.length > 0 && (
                        <table className="compare-revision-table" aria-label="Financial schedule discrepancies">
                          <thead>
                            <tr><th>Kind</th><th>Row</th><th>Before</th><th>After</th><th>Delta (¢)</th><th>Waiver</th></tr>
                          </thead>
                          <tbody>
                            {diffResult.financial.findings.map((f, i) => (
                              <tr key={i}>
                                <td>{f.kind}</td>
                                <td><bdi dir="auto">{escapeCompareBidi(String(f.label ?? ''))}</bdi></td>
                                <td>{escapeCompareBidi(String((f.beforeValue as Record<string, unknown> | null)?.rawText ?? '—'))}</td>
                                <td>{escapeCompareBidi(String((f.afterValue as Record<string, unknown> | null)?.rawText ?? '—'))}</td>
                                <td>{f.deltaCents ?? '—'}</td>
                                <td>{String(f.waiverStatus ?? 'none')}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      )}
                    </div>
                  )}
                </>
              )}
            </section>
          </div>
        </div>
      )}

      {tab === 'rollforward' && (
        <div className="compare-revision-section">
          <div className="compare-revision-actions">
            <button type="button" disabled={!alignment} onClick={() => void runRollforwardPreview()}>Preview from prior binder…</button>
            <button type="button" className="primary" disabled={!rollPreview || !rollSelected.size} onClick={() => void runRollforwardApply()}>
              Apply {rollSelected.size} selected item(s) to new binder…
            </button>
          </div>
          {rollPreview && (
            <>
              <p className="compare-limits">
                Preview ID: <code>{rollPreview.previewId.slice(0, 12)}</code> · Policy-refused items (waivers, closed exceptions, signatures, human sign-offs) cannot be selected or transferred automatically.
              </p>
              {(rollPreview.droppedNotices?.length ?? 0) > 0 && (
                <div className="compare-error" role="status" aria-label="Details that will not transfer">
                  <strong>Dropped / conditional details before apply:</strong>
                  <ul>
                    {rollPreview.droppedNotices!.map((msg, i) => <li key={i}>{msg}</li>)}
                  </ul>
                </div>
              )}
              <table className="compare-revision-table" aria-label="Rollforward inventory">
                <thead><tr><th>Keep</th><th>Kind</th><th>Label</th><th>Status</th><th>Target</th><th>Reason</th></tr></thead>
                <tbody>
                  {rollPreview.items.map((item) => {
                    const eligible = item.classification === 'transferable' || item.classification === 'uncertain'
                    return (
                      <tr key={item.itemId}>
                        <td>
                          <input type="checkbox" disabled={!eligible} checked={rollSelected.has(item.itemId)}
                            aria-label={`Transfer ${item.label}`}
                            onChange={(e) => {
                              const next = new Set(rollSelected)
                              if (e.target.checked) next.add(item.itemId)
                              else next.delete(item.itemId)
                              setRollSelected(next)
                            }} />
                        </td>
                        <td>{item.kind}</td>
                        <td><bdi dir="auto">{escapeCompareBidi(item.label)}</bdi></td>
                        <td><strong>{item.classification}</strong></td>
                        <td>{item.afterPage !== null ? `p.${item.afterPage + 1}` : '—'}</td>
                        <td>{item.reason}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </>
          )}
          {rollApplyResult && (
            <p className="compare-limits" role="status">
              Saved and reopen-verified: <code>{rollApplyResult.outputSha256.slice(0, 12)}</code> · {rollApplyResult.preservedOpenExceptions} open exception(s) preserved.
            </p>
          )}
        </div>
      )}

      {tab === 'reports' && (
        <div className="compare-revision-section">
          <div className="compare-revision-actions">
            <button type="button" disabled={!alignment} onClick={() => void runReportPreview()}>Refresh report preview</button>
            <button type="button" className="primary" disabled={!alignment} onClick={() => void runReportExport()}>Export PDF, Excel &amp; JSON…</button>
          </div>
          {reportPreview && (
            <div className="compare-revision-card">
              <h3>Included in export (no embedded working session, no auto-print/send)</h3>
              <ul>
                {Object.entries(reportPreview.counts).map(([k, v]) => <li key={k}><strong>{k}:</strong> {v}</li>)}
              </ul>
              {(reportPreview.incompletePairs?.length ?? 0) > 0 && (
                <p className="compare-error" role="status">
                  Incomplete page pairs ({reportPreview.incompletePairs!.length}): {reportPreview.incompletePairs!.slice(0, 12).join(', ')}
                </p>
              )}
              {(reportPreview.uncomparedPairCount ?? 0) > 0 && (
                <p className="compare-error" role="status">
                  Uncompared matched pairs ({reportPreview.uncomparedPairCount}): {(reportPreview.uncomparedPairs ?? []).slice(0, 12).join(', ')}
                </p>
              )}
              <p className="compare-limits">Sections: {reportPreview.sections.join(' · ')}</p>
            </div>
          )}
          {reportExportResult && (
            <div className="compare-revision-card" role="status">
              <h3>Reconciled export complete ({reportExportResult.reconciled ? 'COUNTS VERIFIED' : 'CHECK'})</h3>
              <ul>
                <li>PDF: {reportExportResult.pdf.bytes} bytes (<code>{reportExportResult.pdf.sha256.slice(0, 12)}</code>)</li>
                <li>Excel (.xlsx): {reportExportResult.xlsx.bytes} bytes (<code>{reportExportResult.xlsx.sha256.slice(0, 12)}</code>)</li>
                <li>JSON: {reportExportResult.json.bytes} bytes (<code>{reportExportResult.json.sha256.slice(0, 12)}</code>)</li>
              </ul>
            </div>
          )}
        </div>
      )}

      {tab === 'history' && (
        <div className="compare-revision-section">
          <table className="compare-revision-table" aria-label="Reviewer decision history">
            <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Reason</th></tr></thead>
            <tbody>
              {decisions.map((d) => (
                <tr key={d.id}>
                  <td>{d.at}</td>
                  <td><strong>{d.actorKind}</strong></td>
                  <td>{d.action}</td>
                  <td><bdi dir="auto">{escapeCompareBidi(d.reason ?? '')}</bdi></td>
                </tr>
              ))}
              {!decisions.length && <tr><td colSpan={4}>No reviewer decisions recorded yet.</td></tr>}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
