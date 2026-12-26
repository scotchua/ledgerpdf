import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { escapeCompareBidi, type ComparePageResult, type CompareSelection,
  type CompareSide, type CompareRangeRow, COMPARE_RANGE_LIMIT } from '../../../shared/compare-pages'
import { CompareDocumentOverview, type DocumentOverview } from './CompareDocumentOverview'
import { CompareRevisionWorkspace } from './CompareRevisionWorkspace'
import { overviewCategory, overviewFlags } from './compare-document-categories'
import type { BinderPageOriginal } from '../edit-copy-original'

type CompareView = 'pair' | 'overview' | 'range-detail' | 'revision'
const OVERVIEW_WINDOW_LIMIT = 200

function errorMessage(error: unknown): string {
  if (!(error instanceof Error)) return 'These pages could not be compared. Choose the PDFs again.'
  const cleaned = error.message.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '').trim()
  return cleaned || 'These pages could not be compared. Choose the PDFs again.'
}

function imageUrl(base64: string): string {
  return `data:image/png;base64,${base64}`
}

function pageNumber(draft: string, count: number): number | null {
  const value = Number(draft)
  return Number.isInteger(value) && value >= 1 && value <= count ? value - 1 : null
}

export function ComparePagesWorkspace({ binderPage = null, onClose }: { binderPage?: BinderPageOriginal | null; onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const closeRef = useRef<() => void>(() => {})
  const beforeButton = useRef<HTMLButtonElement>(null)
  const detailBackButton = useRef<HTMLButtonElement>(null)
  const returnPosition = useRef<number | null>(null)
  const overviewRunInFlight = useRef(false)
  const generation = useRef(0)
  const sideGen = useRef<Record<CompareSide, number>>({ before: 0, after: 0 })
  const initialBinderPageRef = useRef(binderPage)
  // A canceled picker leaves the binder page to open after all.
  const [openAgain, setOpenAgain] = useState(0)
  const [before, setBefore] = useState<CompareSelection | null>(null)
  const [after, setAfter] = useState<CompareSelection | null>(null)
  const [beforePage, setBeforePage] = useState(0)
  const [afterPage, setAfterPage] = useState(0)
  const [beforeDraft, setBeforeDraft] = useState('1')
  const [afterDraft, setAfterDraft] = useState('1')
  const [choosingSides, setChoosingSides] = useState<Record<CompareSide, boolean>>({ before: false, after: false })
  const choosing = choosingSides.before || choosingSides.after
  const setChoosing = (side: CompareSide, on: boolean): void => setChoosingSides((prev) => ({ ...prev, [side]: on }))
  const [comparing, setComparing] = useState(false)
  const [result, setResult] = useState<ComparePageResult | null>(null)
  const [diffOpen, setDiffOpen] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [view, setView] = useState<CompareView>('pair')
  const [overview, setOverview] = useState<DocumentOverview | null>(null)
  const [overviewBusy, setOverviewBusy] = useState(false)
  const [overviewError, setOverviewError] = useState('')
  const [overviewStartDraft, setOverviewStartDraft] = useState('1')
  const [detailRow, setDetailRow] = useState<CompareRangeRow | null>(null)

  useLayoutEffect(() => {
    if (view === 'range-detail') detailBackButton.current?.focus()
    else if (view === 'overview' && returnPosition.current !== null) {
      const position = returnPosition.current
      returnPosition.current = null
      dialog.current?.querySelector<HTMLButtonElement>(`[data-compare-position="${position}"]`)?.focus()
    }
  }, [view])

  useLayoutEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const background = document.querySelector<HTMLElement>('.app')
    if (background) background.inert = true
    beforeButton.current?.focus()
    return () => {
      ++generation.current
      if (background) background.inert = false
      if (previous?.isConnected) previous.focus()
    }
  }, [])

  useEffect(() => {
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        closeRef.current()
      } else if (event.key === 'Tab' && dialog.current && !dialog.current.contains(document.activeElement)) {
        event.preventDefault()
        const controls = [...dialog.current.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), [tabindex="0"]')]
          .filter((item) => item.offsetParent !== null)
        ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
      }
    }
    document.addEventListener('keydown', onKey, true)
    return () => document.removeEventListener('keydown', onKey, true)
  }, [])

  useLayoutEffect(() => {
    const active = document.activeElement
    if (dialog.current && (!dialog.current.contains(active) ||
        (active instanceof HTMLButtonElement && active.disabled)))
      dialog.current.focus()
  }, [choosing, comparing, result, overviewBusy, view, overview])

  const invalidate = (): void => {
    ++generation.current
    setComparing(false)
    setResult(null)
    setDiffOpen(false)
    setError('')
  }

  const discardOverview = (): void => {
    ++generation.current
    overviewRunInFlight.current = false
    setOverviewBusy(false)
    setOverview(null)
    setOverviewError('')
    setDetailRow(null)
  }

  const close = (): void => {
    ++generation.current
    overviewRunInFlight.current = false
    onClose()
  }
  closeRef.current = close

  useEffect(() => {
    const initial = initialBinderPageRef.current
    if (!initial) return
    if (!initial.available) {
      setNotice(initial.reason)
      return
    }
    const sideRun = ++sideGen.current.before
    setChoosing('before', true)
    setError('')
    setNotice('')
    void (async () => {
      try {
        const opened = await window.wpt.compareOpenOriginal('before', initial.request)
        if (sideRun !== sideGen.current.before) return
        setBefore({ sourceId: opened.sourceId, name: opened.name, sha256: opened.sha256, pageCount: opened.pageCount })
        setBeforePage(opened.pageIndex)
        setBeforeDraft(String(opened.pageIndex + 1))
      } catch (reason) {
        if (sideRun === sideGen.current.before) setNotice(errorMessage(reason))
      } finally {
        if (sideRun === sideGen.current.before) setChoosing('before', false)
      }
    })()
    return () => { ++sideGen.current.before }
  }, [openAgain])
  useEffect(() => () => {
    ++sideGen.current.before
    ++sideGen.current.after
  }, [])

  const choose = async (side: CompareSide): Promise<void> => {
    invalidate()
    discardOverview()
    setNotice('')
    if (view === 'range-detail') setView('overview')
    const sideRun = ++sideGen.current[side]
    setChoosing(side, true)
    try {
      const picked = await window.wpt.compareChoose(side)
      if (sideRun !== sideGen.current[side]) return
      if (!picked) {
        if (side === 'before' && !before) setOpenAgain(n => n + 1)
        return
      }
      invalidate()
      discardOverview()
      if (side === 'before') { setBefore(picked); setBeforePage(0); setBeforeDraft('1') }
      else { setAfter(picked); setAfterPage(0); setAfterDraft('1') }
    } catch (reason) {
      if (sideRun === sideGen.current[side]) setError(errorMessage(reason))
    } finally {
      if (sideRun === sideGen.current[side]) setChoosing(side, false)
    }
  }

  const setPage = (side: CompareSide, value: number): void => {
    const selected = side === 'before' ? before : after
    if (!selected || value < 0 || value >= selected.pageCount) return
    invalidate()
    setDetailRow(null)
    if (side === 'before') { setBeforePage(value); setBeforeDraft(String(value + 1)) }
    else { setAfterPage(value); setAfterDraft(String(value + 1)) }
  }

  const commitPage = (side: CompareSide): void => {
    const selected = side === 'before' ? before : after
    const draft = side === 'before' ? beforeDraft : afterDraft
    const current = side === 'before' ? beforePage : afterPage
    const parsed = selected ? pageNumber(draft, selected.pageCount) : null
    if (parsed === null) {
      if (side === 'before') setBeforeDraft(String(current + 1))
      else setAfterDraft(String(current + 1))
      return
    }
    setPage(side, parsed)
  }

  const comparePair = async (requestedBefore: number, requestedAfter: number): Promise<void> => {
    if (!before || !after || choosing || comparing) return
    const request = { beforeId: before.sourceId, afterId: after.sourceId,
      beforePage: requestedBefore, afterPage: requestedAfter }
    setBeforePage(requestedBefore)
    setAfterPage(requestedAfter)
    const run = ++generation.current
    setComparing(true)
    setResult(null)
    setDiffOpen(false)
    setError('')
    try {
      const reply = await window.wpt.comparePages(request)
      if (run !== generation.current) return
      if (reply.beforeSha256 !== before.sha256 || reply.afterSha256 !== after.sha256 ||
          reply.beforePage !== requestedBefore || reply.afterPage !== requestedAfter) {
        throw new Error('A PDF or page changed during comparison. Choose the PDFs again.')
      }
      setResult(reply)
    } catch (reason) {
      if (run === generation.current) setError(errorMessage(reason))
    } finally {
      if (run === generation.current) setComparing(false)
    }
  }

  const compare = async (): Promise<void> => {
    if (!before || !after) return
    const requestedBefore = pageNumber(beforeDraft, before.pageCount)
    const requestedAfter = pageNumber(afterDraft, after.pageCount)
    if (requestedBefore === null || requestedAfter === null) {
      setError('Choose an existing physical page number in each PDF.')
      return
    }
    setDetailRow(null)
    await comparePair(requestedBefore, requestedAfter)
  }

  const switchView = (next: CompareView): void => {
    ++generation.current
    overviewRunInFlight.current = false
    setComparing(false)
    if (overviewBusy) setOverview((current) => current ? { ...current, stopped: true } : null)
    setOverviewBusy(false)
    setResult(null)
    setDiffOpen(false)
    setError('')
    setOverviewError('')
    setDetailRow(null)
    setView(next)
  }

  const loadOverview = async (start: number, existing: DocumentOverview | null): Promise<void> => {
    if (!before || !after || choosing || overviewRunInFlight.current) return
    const total = Math.max(before.pageCount, after.pageCount)
    const base: DocumentOverview = existing ?? { start, rows: [], beforeSha256: before.sha256,
      afterSha256: after.sha256, beforeCount: before.pageCount, afterCount: after.pageCount, stopped: false }
    const windowEnd = Math.min(total, base.start + OVERVIEW_WINDOW_LIMIT)
    if (base.start + base.rows.length >= windowEnd) return
    overviewRunInFlight.current = true
    const run = ++generation.current
    setResult(null)
    setComparing(false)
    setOverview({ ...base, stopped: false })
    setOverviewBusy(true)
    setOverviewError('')
    try {
      let completed = [...base.rows]
      while (base.start + completed.length < windowEnd) {
        if (run !== generation.current) return
        const next = base.start + completed.length
        const limit = Math.min(COMPARE_RANGE_LIMIT, windowEnd - next)
        const reply = await window.wpt.compareRange({ beforeId: before.sourceId, afterId: after.sourceId,
          startPage: next, limit })
        if (run !== generation.current) return
        if (reply.beforeSha256 !== before.sha256 || reply.afterSha256 !== after.sha256 ||
            reply.beforeCount !== before.pageCount || reply.afterCount !== after.pageCount ||
            reply.startPage !== next || reply.rows.length !== limit ||
            reply.rows.some((row, i) => row.page !== next + i))
          throw new Error('The selected PDFs changed during this overview. Choose both PDFs again.')
        completed = [...completed, ...reply.rows]
        setOverview({ ...base, rows: completed, stopped: false })
      }
    } catch (reason) {
      if (run === generation.current) {
        setOverview(null)
        setOverviewError(`Prior overview rows were withdrawn because this batch could not be verified. ${errorMessage(reason)} Start the overview again to retry.`)
      }
    } finally {
      if (run === generation.current) {
        overviewRunInFlight.current = false
        setOverviewBusy(false)
      }
    }
  }

  const startOverview = (): void => {
    if (!before || !after) return
    const total = Math.max(before.pageCount, after.pageCount)
    const parsed = pageNumber(overviewStartDraft, total)
    if (parsed === null) {
      setOverviewError(`Choose a physical position from 1 to ${total}.`)
      return
    }
    void loadOverview(parsed, null)
  }

  const stopOverview = (): void => {
    ++generation.current
    overviewRunInFlight.current = false
    setOverviewBusy(false)
    setOverview((current) => current ? { ...current, stopped: true } : null)
  }

  const openOverviewRow = (row: CompareRangeRow): void => {
    if (overviewRunInFlight.current) return
    ++generation.current
    if (overviewBusy) setOverview((current) => current ? { ...current, stopped: true } : null)
    setOverviewBusy(false)
    setDetailRow(row)
    setView('range-detail')
    setResult(null)
    setDiffOpen(false)
    setError('')
    if (row.kind === 'pair') void comparePair(row.page, row.page)
  }

  const returnToOverview = (): void => {
    ++generation.current
    setComparing(false)
    setResult(null)
    setDiffOpen(false)
    setError('')
    returnPosition.current = detailRow?.page ?? null
    setDetailRow(null)
    setView('overview')
  }

  const trapKeys = (event: React.KeyboardEvent): void => {
    event.stopPropagation()
    if (event.key !== 'Tab') return
    const controls = [...(dialog.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), [tabindex="0"]') ?? [])]
      .filter((item) => item.offsetParent !== null)
    if (!controls.length) return
    if (document.activeElement === dialog.current) {
      event.preventDefault()
      ;(event.shiftKey ? controls.at(-1) : controls[0])?.focus()
    } else if (event.shiftKey && document.activeElement === controls[0]) { event.preventDefault(); controls.at(-1)?.focus() }
    else if (!event.shiftKey && document.activeElement === controls.at(-1)) { event.preventDefault(); controls[0].focus() }
  }

  const pageControl = (side: CompareSide, selected: CompareSelection | null, page: number, draft: string): React.JSX.Element =>
    <div className="compare-page-control">
      <button type="button" onClick={() => setPage(side, page - 1)} disabled={!selected || page === 0}>
        Previous</button>
      <label>{side === 'before' ? 'Before' : 'After'} page
        <input type="number" inputMode="numeric" min={1} max={selected?.pageCount}
          aria-label={`${side === 'before' ? 'Before' : 'After'} physical page number`}
          value={draft} disabled={!selected}
          onChange={(event) => {
            invalidate()
            if (side === 'before') setBeforeDraft(event.target.value)
            else setAfterDraft(event.target.value)
          }}
          onBlur={() => commitPage(side)}
          onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); commitPage(side) } }} />
        {selected ? `of ${selected.pageCount}` : ''}</label>
      <button type="button" onClick={() => setPage(side, page + 1)} disabled={!selected || page >= selected.pageCount - 1}>
        Next</button>
    </div>

  const removed = result?.removedLines.slice(0, 100) ?? []
  const added = result?.addedLines.slice(0, 100) ?? []
  const lineOrderOnly = !!result && result.textReordered === true && !result.textTruncated &&
    result.removedLines.length === 0 && result.addedLines.length === 0
  const nativePresence = result && (!result.beforeHasNativeText || !result.afterHasNativeText)
    ? !result.beforeHasNativeText && !result.afterHasNativeText
      ? 'Neither page has native text. No OCR was run; their visible pages were still compared on white.'
      : `${result.beforeHasNativeText ? 'After' : 'Before'} page has no native text. No OCR was run; its visible page was still compared on white.`
    : ''

  return createPortal(<div className="compare-backdrop">
    <section ref={dialog} className="compare-workspace" role="dialog" aria-modal="true" aria-label="Compare PDF pages" tabIndex={-1}
      onKeyDown={trapKeys}>
      <header className="compare-head">
        <div><h2>Compare pages</h2><p>{view === 'pair'
          ? 'Select two saved PDFs and the physical page in each. The open binder stays unchanged.'
          : 'Select two saved PDFs to compare physical positions. The open binder stays unchanged.'}</p></div>
        <button type="button" aria-label="Close Compare pages" onClick={close}>Close</button>
      </header>
      <div className="compare-modes" aria-label="Comparison view">
        <button type="button" aria-pressed={view === 'pair'} onClick={() => switchView('pair')}>Page pair</button>
        <button type="button" aria-pressed={view === 'overview' || view === 'range-detail'} onClick={() => switchView('overview')}>
          Document overview</button>
        <button type="button" aria-pressed={view === 'revision'} onClick={() => switchView('revision')}>
          Document revision</button>
      </div>
      <div className="compare-choices">
        <section aria-label="Before PDF">
          <div className="compare-file"><button ref={beforeButton} type="button"
            onClick={() => void choose('before')}>{before ? 'Choose different before PDF…' : 'Choose before PDF…'}</button>
            <strong><bdi dir="auto">{before ? escapeCompareBidi(before.name) : 'No PDF selected'}</bdi></strong></div>
          {view === 'pair' && pageControl('before', before, beforePage, beforeDraft)}
        </section>
        <section aria-label="After PDF">
          <div className="compare-file"><button type="button"
            onClick={() => void choose('after')}>{after ? 'Choose different after PDF…' : 'Choose after PDF…'}</button>
            <strong><bdi dir="auto">{after ? escapeCompareBidi(after.name) : 'No PDF selected'}</bdi></strong></div>
          {view === 'pair' && pageControl('after', after, afterPage, afterDraft)}
        </section>
      </div>
      {notice && <p className="compare-limits" role="status">{notice}</p>}
      {view === 'pair' && <div className="compare-command">
        <span>{before && after ? before.sha256 === after.sha256 ? 'Same PDF revision selected' : 'Different PDF revisions selected'
          : 'Choose both PDFs to compare pages.'}</span>
        <button type="button" className="compare-primary primary" disabled={!before || !after || choosing || comparing}
          onClick={() => void compare()}>{comparing ? 'Comparing…' : 'Compare selected pages'}</button>
      </div>}
      {view === 'overview' && before && after && <CompareDocumentOverview before={before} after={after}
        overview={overview} startDraft={overviewStartDraft} onStartDraft={(value) => {
          if (value !== overviewStartDraft) { discardOverview(); setOverviewStartDraft(value) }
        }}
        busy={overviewBusy} error={overviewError} onStart={startOverview}
        onResume={() => { if (overview) void loadOverview(overview.start, overview) }}
        onNextWindow={() => {
          if (!overview) return
          const start = overview.start + OVERVIEW_WINDOW_LIMIT
          setOverviewStartDraft(String(start + 1))
          void loadOverview(start, null)
        }}
        onStop={stopOverview} onDiscard={discardOverview} onRow={openOverviewRow} />}
      {view === 'overview' && (!before || !after) &&
        <p className="compare-limits">Choose both saved PDFs to start a document overview.</p>}
      {view === 'revision' && before && after &&
        <CompareRevisionWorkspace key={`${before.sourceId}:${after.sourceId}`} before={before} after={after} />}
      {view === 'revision' && (!before || !after) &&
        <p className="compare-limits">Choose both saved PDFs to start whole-document revision comparison and rollforward.</p>}
      {view === 'range-detail' && detailRow && <div className="compare-range-detail-head">
        <button ref={detailBackButton} type="button" onClick={returnToOverview}>Back to document overview</button>
        <div><h3>Physical position {detailRow.page + 1}: {overviewCategory(detailRow)}</h3>
          <p>{detailRow.kind === 'pair' ?
            `${overviewFlags(detailRow).join(' · ') || 'No sampled change found'}. The page-pair detail follows.` :
            detailRow.kind === 'beforeOnly' ? 'Only the Before PDF has a page at this position.' :
            detailRow.kind === 'afterOnly' ? 'Only the After PDF has a page at this position.' :
            'The two pages could not be compared at this position; no clean result was recorded.'}</p></div>
      </div>}
      {view === 'range-detail' && comparing && <p role="status">Loading this page pair…</p>}
      {error && <p className="compare-error" role="alert">{error}</p>}
      {result && before && after && <div className="compare-result">
        <div className="compare-findings" role="status">
          <span>{!result.beforeHasNativeText && !result.afterHasNativeText ? 'No native text on either page' :
            result.textChanged === null ? 'Native text comparison unavailable' :
            lineOrderOnly ? 'Line order changed' : result.textChanged ? 'Native text changed' : 'No native text change found'}</span>
          <span>{result.appearanceChanged ? 'Sampled appearance changed' : 'No sampled appearance change found'}</span>
          <span>{result.transparencyChanged ? 'Underlying ink/transparency changed' : 'No underlying ink/transparency change found'}</span>
          <span>{result.geometryChanged ? 'Page geometry changed' : 'Page geometry unchanged'}</span>
          <span>{result.regionsTruncated ? 'At least ' : ''}{result.regions.length} sampled visual region{result.regions.length === 1 ? '' : 's'}</span>
        </div>
        {nativePresence && <p className="compare-limits">{nativePresence}</p>}
        {(result.textTruncated || result.regionsTruncated) && <p className="compare-limits">
          {result.textTruncated && 'Native text lines were limited. '}
          {result.regionsTruncated && 'Additional visual regions were not shown.'}
        </p>}
        <div className="compare-images">
          <figure><figcaption>Before · <bdi dir="auto">{escapeCompareBidi(before.name)}</bdi> · physical page {result.beforePage + 1}</figcaption>
            <img src={imageUrl(result.beforeImage)} alt={`Before PDF physical page ${result.beforePage + 1}`} /></figure>
          <figure><figcaption>After · <bdi dir="auto">{escapeCompareBidi(after.name)}</bdi> · physical page {result.afterPage + 1}</figcaption>
            <img src={imageUrl(result.afterImage)} alt={`After PDF physical page ${result.afterPage + 1}`} /></figure>
        </div>
        <div className="compare-diff-control">
          <button type="button" aria-expanded={diffOpen} onClick={() => setDiffOpen((open) => !open)}>
            {diffOpen ? 'Hide difference view' : 'Show difference view'}</button>
          {diffOpen && <figure><figcaption>Sampled visual difference for these two pages</figcaption>
            <img src={imageUrl(result.diffImage)} alt="Sampled page difference" /></figure>}
        </div>
        {result.textChanged === null ? <p className="compare-limits">Native text extraction reached its limit, so these lines could not be compared reliably.</p> :
          lineOrderOnly ? <p className="compare-limits">The same native lines appear in a different order.</p> : <div className="compare-lines">
          <section aria-label="Removed native text lines"><h3>Removed from before</h3>
            {removed.length ? <ul>{removed.map((line, index) => <li key={`${index}:${line}`}><bdi dir="auto">{escapeCompareBidi(line)}</bdi></li>)}</ul>
              : <p>No removed native lines reported.</p>}</section>
          <section aria-label="Added native text lines"><h3>Added in after</h3>
            {added.length ? <ul>{added.map((line, index) => <li key={`${index}:${line}`}><bdi dir="auto">{escapeCompareBidi(line)}</bdi></li>)}</ul>
              : <p>No added native lines reported.</p>}</section>
        </div>}
        {(result.removedLines.length > removed.length || result.addedLines.length > added.length) &&
          <p className="compare-limits">Only the first 100 native lines in each direction are displayed.</p>}
        <p className="compare-scope">This result compares the selected physical pages. Appearance was sampled on white and can miss very small changes; it does not establish that either whole PDF is identical.</p>
      </div>}
      <footer className="compare-foot">Read only · Tab moves between controls · Escape closes Compare pages.</footer>
    </section>
  </div>, document.body)
}
