import { useEffect, useRef } from 'react'
import { formatBinderPageLabel, sourceOf, type Session } from '../session'
import { binderFindHitKey, type BinderFindHit, type BinderFindState } from '../useBinderFind'
import { canAppendFoundFigure, isPrintedAmount } from '../printed-figures'

export function BinderFindPanel({ session, query, ocr, state, searchable, unsearchable, imageNeedsOcr,
  activeKey, checking, invalidated, focusSeq, selectedFigure, tapeId, tapeNotice, onTape, onAddFigure,
  onQuery, onOcr, onSelect, onStep, onStop, onClose }: {
  session: Session
  query: string
  ocr: boolean
  state: BinderFindState
  searchable: number
  unsearchable: number
  imageNeedsOcr: number
  activeKey: string | null
  selectedFigure: BinderFindHit | null
  checking: boolean
  invalidated: boolean
  focusSeq: number
  onQuery: (value: string) => void
  onOcr: (value: boolean) => void
  onSelect: (hit: BinderFindHit) => void
  onStep: (direction: -1 | 1) => void
  onStop: () => void
  onClose: () => void
  tapeId: string
  tapeNotice: string
  onTape: (id: string) => void
  onAddFigure: () => void
}): React.JSX.Element {
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => { input.current?.focus(); input.current?.select() }, [focusSeq])
  const hits = invalidated ? [] : state.hits
  const activeIndex = hits.findIndex((hit) => binderFindHitKey(hit) === activeKey)
  const pageIndex = new Map(session.pages.map((page, index) => [page.id, index]))
  const tapes = (session.tapes ?? []).filter((tape) => !tape.footing && pageIndex.has(tape.page))
  const destination = tapes.find((tape) => tape.id === tapeId)
  const active = selectedFigure
  const matchPage = active && session.pages[pageIndex.get(active.pageId) ?? -1]
  const canLink = active?.source === 'native' && matchPage && sourceOf(session, matchPage)?.kind === 'pdf' &&
    isPrintedAmount(active.text)

  return <aside className="binder-find-panel" role="search" aria-label="Find in binder"
    onKeyDown={(event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'f') {
        event.preventDefault(); event.stopPropagation(); input.current?.focus(); input.current?.select(); return
      }
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'g') {
        event.preventDefault(); event.stopPropagation(); onStep(event.shiftKey ? -1 : 1); return
      }
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); onClose(); return }
      if (event.key === 'Enter' && event.target === input.current) {
        event.preventDefault(); event.stopPropagation(); onStep(event.shiftKey ? -1 : 1); return
      }
      if (!event.metaKey && !event.ctrlKey) event.stopPropagation()
    }}>
    <div className="binder-find-head">
      <h2>Find in binder</h2>
      <button type="button" className="binder-find-close" aria-label="Close Find" onClick={onClose}>Close</button>
    </div>
    <div className="binder-find-controls">
      <input ref={input} type="search" value={query} onChange={(event) => onQuery(event.target.value)}
        aria-label="Find in binder" placeholder="Amount, word, or phrase" spellCheck={false} />
      <label><input type="checkbox" aria-label="Include OCR" checked={ocr}
        onChange={(event) => onOcr(event.target.checked)} /> Include OCR on scanned pages</label>
    </div>
    <div className="binder-find-nav">
      <button type="button" aria-label="Previous match" disabled={!hits.length}
        onClick={() => onStep(-1)}>Previous</button>
      <span aria-live="polite">{hits.length ? `${activeIndex < 0 ? 0 : activeIndex + 1} of ${hits.length}` : '0 matches'}</span>
      <button type="button" aria-label="Next match" disabled={!hits.length}
        onClick={() => onStep(1)}>Next</button>
      {state.searching && <button type="button" aria-label="Stop search" onClick={onStop}>Stop</button>}
    </div>
    <div className="binder-find-status" role="status" aria-live="polite">
      {invalidated ? 'Source changed while opening a match. Search again after reopening the binder.' :
        state.error ? state.error :
        !query.trim() ? 'Enter a word, amount, or phrase.' :
        !searchable ? 'No pages have a verified searchable source available for Find.' :
        checking ? 'Checking the selected page against its current source…' :
        state.searching ? `Searching ${state.scanned} of ${searchable} searchable pages…` :
        state.scanned < searchable && !state.capped && !state.error ?
          `Stopped after ${state.scanned} of ${searchable} searchable pages · ${hits.length} match${hits.length === 1 ? '' : 'es'} so far.` :
        `${hits.length} match${hits.length === 1 ? '' : 'es'} across ${state.scanned} searched pages.`}
      {imageNeedsOcr > 0 && <p>{imageNeedsOcr} image page{imageNeedsOcr === 1 ? '' : 's'} {imageNeedsOcr === 1 ? 'requires' : 'require'} Include OCR.</p>}
      {unsearchable - imageNeedsOcr > 0 && <p>{unsearchable - imageNeedsOcr} page{unsearchable - imageNeedsOcr === 1 ? '' : 's'} unavailable or unsupported for Find.</p>}
      {state.skipped > 0 && <p>{state.skipped} page{state.skipped === 1 ? '' : 's'} skipped during extraction.</p>}
      {state.truncated > 0 && <p>Text was truncated on {state.truncated} page{state.truncated === 1 ? '' : 's'}; results may be incomplete.</p>}
      {state.unlocatable > 0 && <p>{state.unlocatable} text match{state.unlocatable === 1 ? '' : 'es'} could not be placed on a visible part of the page.</p>}
      {state.ocrErrors.length > 0 && <p>OCR failed on {state.ocrErrors.length} page{state.ocrErrors.length === 1 ? '' : 's'}; partial results shown.</p>}
      {state.capped && <p>Showing up to {hits.length} matches. Refine the query to check for more.</p>}
    </div>
    <div className="binder-find-results" aria-label="Find results">
      {hits.map((hit) => {
        const index = pageIndex.get(hit.pageId)
        const page = index === undefined ? undefined : session.pages[index]
        const logical = index === undefined ? '' : formatBinderPageLabel(session, index)
        const label = index === undefined ? 'Unavailable page' :
          `Page ${index + 1}${logical === String(index + 1) ? '' : ` · ${logical}`}`
        const sourceName = page ? sourceOf(session, page)?.name ?? 'Unknown source' : 'Unknown source'
        const origin = hit.source === 'ocr' ? `OCR${hit.confidence === undefined ? '' : ` · ${Math.round(hit.confidence)}% confidence`}`
          : hit.source === 'unverified' ? 'Unverified text layer' : 'Native text'
        return <button type="button" key={binderFindHitKey(hit)} className="binder-find-result"
          aria-current={binderFindHitKey(hit) === activeKey ? 'true' : undefined}
          aria-label={`${label}, ${origin}, ${hit.row || hit.text}`}
          onClick={() => onSelect(hit)}>
          <span className="binder-find-result-page">{label}</span>
          <strong>{hit.row || hit.text}</strong>
          <span className="binder-find-result-origin">{sourceName} · {origin}</span>
        </button>
      })}
    </div>
    {tapes.length > 0 && <div className="binder-find-tape">
      <label>Destination tape
        <select aria-label="Destination tape" disabled={checking}
          value={tapes.some(t => t.id === tapeId) ? tapeId : ''} onChange={e => onTape(e.target.value)}>
          <option value="">Choose a tape</option>
          {tapes.map(tape => <option key={tape.id} value={tape.id}>
            {tape.title || tape.id} · page {(pageIndex.get(tape.page) ?? 0) + 1}
          </option>)}
        </select>
      </label>
      <button type="button" disabled={!canLink || checking || !destination || !canAppendFoundFigure(destination)}
        onClick={onAddFigure}>Add to tape</button>
      {canLink && <p>Inspect the page first. This uses PDF-native text and a rendered ink check; it does not visually read the digits.</p>}
      <p role="status">{destination && !canAppendFoundFigure(destination)
        ? 'This tape has reached the 1,000-row limit.' : tapeNotice}</p>
    </div>}
  </aside>
}
