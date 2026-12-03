import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { escapeCompareBidi, type ComparePageResult, type CompareSelection,
  type CompareSide } from '../../../shared/compare-pages'

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : 'These pages could not be compared. Choose the PDFs again.'
}

function imageUrl(base64: string): string {
  return `data:image/png;base64,${base64}`
}

function pageNumber(draft: string, count: number): number | null {
  const value = Number(draft)
  return Number.isInteger(value) && value >= 1 && value <= count ? value - 1 : null
}

export function ComparePagesWorkspace({ onClose }: { onClose: () => void }): React.JSX.Element {
  const dialog = useRef<HTMLElement>(null)
  const closeRef = useRef<() => void>(() => {})
  const beforeButton = useRef<HTMLButtonElement>(null)
  const generation = useRef(0)
  const [before, setBefore] = useState<CompareSelection | null>(null)
  const [after, setAfter] = useState<CompareSelection | null>(null)
  const [beforePage, setBeforePage] = useState(0)
  const [afterPage, setAfterPage] = useState(0)
  const [beforeDraft, setBeforeDraft] = useState('1')
  const [afterDraft, setAfterDraft] = useState('1')
  const [choosing, setChoosing] = useState<CompareSide | null>(null)
  const [comparing, setComparing] = useState(false)
  const [result, setResult] = useState<ComparePageResult | null>(null)
  const [diffOpen, setDiffOpen] = useState(false)
  const [error, setError] = useState('')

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
  }, [choosing, comparing, result])

  const invalidate = (): void => {
    ++generation.current
    setComparing(false)
    setResult(null)
    setDiffOpen(false)
    setError('')
  }

  const close = (): void => {
    ++generation.current
    onClose()
  }
  closeRef.current = close

  const choose = async (side: CompareSide): Promise<void> => {
    if (choosing) return
    invalidate()
    const run = ++generation.current
    setChoosing(side)
    try {
      const picked = await window.wpt.compareChoose(side)
      if (run !== generation.current || !picked) return
      if (side === 'before') { setBefore(picked); setBeforePage(0); setBeforeDraft('1') }
      else { setAfter(picked); setAfterPage(0); setAfterDraft('1') }
    } catch (reason) {
      if (run === generation.current) setError(errorMessage(reason))
    } finally {
      if (run === generation.current) setChoosing(null)
    }
  }

  const setPage = (side: CompareSide, value: number): void => {
    const selected = side === 'before' ? before : after
    if (!selected || value < 0 || value >= selected.pageCount) return
    invalidate()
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

  const compare = async (): Promise<void> => {
    if (!before || !after || choosing || comparing) return
    const requestedBefore = pageNumber(beforeDraft, before.pageCount)
    const requestedAfter = pageNumber(afterDraft, after.pageCount)
    if (requestedBefore === null || requestedAfter === null) {
      setError('Choose an existing physical page number in each PDF.')
      return
    }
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
        <div><h2>Compare pages</h2><p>Select two saved PDFs and the physical page in each. The open binder stays unchanged.</p></div>
        <button type="button" aria-label="Close Compare pages" onClick={close}>Close</button>
      </header>
      <div className="compare-choices">
        <section aria-label="Before PDF">
          <div className="compare-file"><button ref={beforeButton} type="button" disabled={!!choosing}
            onClick={() => void choose('before')}>Choose before PDF…</button>
            <strong><bdi dir="auto">{before ? escapeCompareBidi(before.name) : 'No PDF selected'}</bdi></strong></div>
          {pageControl('before', before, beforePage, beforeDraft)}
        </section>
        <section aria-label="After PDF">
          <div className="compare-file"><button type="button" disabled={!!choosing}
            onClick={() => void choose('after')}>Choose after PDF…</button>
            <strong><bdi dir="auto">{after ? escapeCompareBidi(after.name) : 'No PDF selected'}</bdi></strong></div>
          {pageControl('after', after, afterPage, afterDraft)}
        </section>
      </div>
      <div className="compare-command">
        <span>{before && after ? before.sha256 === after.sha256 ? 'Same PDF revision selected' : 'Different PDF revisions selected'
          : 'Choose both PDFs to compare pages.'}</span>
        <button type="button" className="compare-primary primary" disabled={!before || !after || !!choosing || comparing}
          onClick={() => void compare()}>{comparing ? 'Comparing…' : 'Compare selected pages'}</button>
      </div>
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
